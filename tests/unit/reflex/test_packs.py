import math
from pathlib import Path

import pytest
from assertions import assert_unchained
from pydantic import JsonValue

from orvane.reflex.budget import UTTERANCE_BUDGET, WorkBudget
from orvane.reflex.catalog import SIGNATURES, IntentKind
from orvane.reflex.errors import GrammarError
from orvane.reflex.grammar import MAX_ELEMENTS, parse_template
from orvane.reflex.normalize import MAX_TOKENS, tokenize
from orvane.reflex.packs import (
    BUILTIN_LANGUAGE,
    BUILTIN_PACK,
    MAX_PACK_TEMPLATES,
    MAX_TEMPLATES_PER_INTENT,
    ControlPhrase,
    GrammarPack,
    Phrase,
    bundled_packs,
    load_pack,
    packs_in,
    parse_pack,
)


def budget() -> WorkBudget:
    return WorkBudget(UTTERANCE_BUDGET)


def pack(phrases: JsonValue, language: JsonValue = "en") -> JsonValue:
    return {"language": language, "phrases": phrases}


def test_a_pack_parses_into_phrases_and_control_phrases() -> None:
    parsed = parse_pack(pack({"undo": ["undo [that]"], "stop": ["Stop it!"]}), source="en.yaml")
    assert parsed.language == "en"
    assert [phrase.kind for phrase in parsed.phrases] == [IntentKind.UNDO, IntentKind.STOP]
    assert parsed.controls == (ControlPhrase(IntentKind.STOP, ("stop", "it")),)
    assert parsed.phrases[0].template.readings(tokenize("undo that"), budget())


@pytest.mark.parametrize(
    ("language", "stored"),
    [("en", "en"), ("EN", "en"), ("sw", "sw"), ("pt-BR", "pt-br"), ("zh-Hant-TW", "zh-hant-tw")],
)
def test_language_tags_are_accepted_in_any_case_and_stored_in_lower_case(
    language: str, stored: str
) -> None:
    assert parse_pack(pack({"undo": ["undo"]}, language), source="p").language == stored


@pytest.mark.parametrize(
    ("document", "problem"),
    [
        ([], "(root)"),
        (pack({"undo": ["undo"]}, "e"), "language: String should match pattern"),
        (pack({"undo": ["undo"]}, "english"), "language: String should match pattern"),
        (pack({}), "phrases: Dictionary should have at least 1 item"),
        (pack({"undo": []}), "phrases.undo: List should have at least 1 item"),
        (pack({"undo": [""]}), "phrases.undo.0: String should have at least 1 character"),
        (pack({"undo": [1]}), "phrases.undo.0: Input should be a valid string"),
        (pack({"undo": "undo"}), "phrases.undo: Input should be a valid array"),
        (pack({"undo": ["undo"] * (MAX_TEMPLATES_PER_INTENT + 1)}), "at most 32 items"),
        (pack({"undo [that]": ["x"]}), "phrases.?.[key]: Input should be"),
        ({"language": "en", "phrases": {"undo": ["u"]}, "extra": 1}, "?: Extra inputs"),
    ],
)
def test_malformed_packs_are_refused_by_location(document: JsonValue, problem: str) -> None:
    with pytest.raises(GrammarError, match=r"^p: ") as caught:
        parse_pack(document, source="p")
    assert problem in str(caught.value)


def test_a_pack_over_the_template_limit_is_refused() -> None:
    kinds = ("undo", "time.tell", "volume.up", "volume.down", "volume.mute")
    per_kind = MAX_PACK_TEMPLATES // len(kinds) + 1
    assert per_kind <= MAX_TEMPLATES_PER_INTENT
    phrases: JsonValue = {kind: [f"word{i}" for i in range(per_kind)] for kind in kinds}
    with pytest.raises(GrammarError, match="at most 128 templates"):
        parse_pack(pack(phrases), source="p")


def test_a_malformed_template_is_refused_with_its_location() -> None:
    with pytest.raises(GrammarError, match=r"^p: phrases\.volume\.set\.1: unbalanced brackets$"):
        parse_pack(pack({"volume.set": ["volume {level}", "volume [to {level}"]}), source="p")


def test_a_template_with_a_slot_its_intent_does_not_take_is_refused() -> None:
    with pytest.raises(GrammarError, match="slot its intent does not take"):
        parse_pack(pack({"undo": ["undo {app}"]}), source="p")


@pytest.mark.parametrize("template", ["stop [it]", "(stop|halt)"])
def test_control_phrases_must_be_plain_words(template: str) -> None:
    with pytest.raises(GrammarError, match=r"phrases\.stop\.0: control phrases must be plain"):
        parse_pack(pack({"stop": [template]}), source="p")


def test_errors_never_quote_pack_text_and_are_not_chained() -> None:
    documents: list[JsonValue] = [
        pack({"SECRET-INTENT": ["x"]}),
        pack({"undo": ["SECRET-WORD ["]}),
        pack({"undo": ["x"]}, "SECRET-LANG"),
        pack({"stop": ["SECRET [x]"]}),
        {"language": "en", "phrases": {"undo": ["x"]}, "SECRET-KEY": 1},
    ]
    for document in documents:
        with pytest.raises(GrammarError) as caught:
            parse_pack(document, source="p")
        assert_unchained(caught.value, "SECRET")


def deeply_nested(depth: int) -> object:
    document: object = []
    for _ in range(depth):
        document = [document]
    return document


@pytest.mark.parametrize(
    "document",
    [
        {"language": "en", "phrases": {"undo": {"SECRET-SET"}}},
        {"language": "en", "phrases": {"undo": [math.nan]}},
        deeply_nested(100_000),
    ],
)
def test_a_document_that_is_not_json_is_refused_cleanly(document: object) -> None:
    with pytest.raises(GrammarError, match=r"^p: \(root\): not a JSON document$") as caught:
        parse_pack(document, source="p")
    assert_unchained(caught.value, "SECRET")


def test_load_pack_reads_a_yaml_file(tmp_path: Path) -> None:
    path = tmp_path / "sw.yaml"
    path.write_text('language: sw\nphrases:\n  volume.up:\n    - "ongeza sauti"\n')
    loaded = load_pack(path)
    assert loaded.language == "sw"
    assert loaded.phrases[0].template.readings(tokenize("Ongeza sauti"), budget())


def test_load_pack_refuses_an_unreadable_or_ambiguous_file_without_chaining(
    tmp_path: Path,
) -> None:
    path = tmp_path / "en.yaml"
    path.write_text("language: en\nlanguage: sw\nphrases: {undo: [undo]}\n")
    with pytest.raises(GrammarError, match=r"en\.yaml") as caught:
        load_pack(path)
    assert_unchained(caught.value)
    with pytest.raises(GrammarError):
        load_pack(tmp_path / "missing.yaml")


def test_the_bundled_packs_load_and_match_their_file_names() -> None:
    packs = bundled_packs()
    assert [p.language for p in packs] == ["en"]
    english = packs[0]
    assert {phrase.kind for phrase in english.phrases} == set(IntentKind)


def test_packs_in_loads_pack_files_by_name_and_skips_others(tmp_path: Path) -> None:
    (tmp_path / "sw.yaml").write_text('language: sw\nphrases: {volume.up: ["ongeza sauti"]}\n')
    (tmp_path / "pt-BR.json").write_text('{"language": "pt-BR", "phrases": {"undo": ["desfazer"]}}')
    (tmp_path / "README.md").write_text("not a pack")
    assert [p.language for p in packs_in(tmp_path)] == ["pt-br", "sw"]


def test_packs_in_refuses_a_pack_whose_language_does_not_match_its_file(tmp_path: Path) -> None:
    (tmp_path / "en.yaml").write_text('language: sw\nphrases: {volume.up: ["ongeza sauti"]}\n')
    with pytest.raises(GrammarError, match=r"^en\.yaml: the language does not match"):
        packs_in(tmp_path)


def test_a_phrase_must_fit_its_intent_however_it_is_built() -> None:
    with pytest.raises(GrammarError, match="not its intent's slots"):
        Phrase(IntentKind.SET_VOLUME, parse_template("louder", {}))
    with pytest.raises(GrammarError, match="not its intent's slots"):
        Phrase(IntentKind.UNDO, parse_template("open {app}", SIGNATURES[IntentKind.OPEN_APP]))
    with pytest.raises(GrammarError, match="control phrases must be plain"):
        Phrase(IntentKind.STOP, parse_template("stop [it]", {}))


def test_every_plain_control_phrase_is_short_enough_to_be_said() -> None:
    assert MAX_ELEMENTS <= MAX_TOKENS


def test_a_pack_is_validated_however_it_is_built() -> None:
    undo = Phrase(IntentKind.UNDO, parse_template("undo", {}))
    with pytest.raises(GrammarError, match="lower-case BCP 47"):
        GrammarPack("EN", (undo,))
    with pytest.raises(GrammarError, match="at most 128 templates"):
        GrammarPack("en", (undo,) * (MAX_PACK_TEMPLATES + 1))
    with pytest.raises(GrammarError, match="at most 32 per intent"):
        GrammarPack("en", (undo,) * (MAX_TEMPLATES_PER_INTENT + 1))


def test_control_phrases_are_derived_from_the_phrases() -> None:
    stop = Phrase(IntentKind.STOP, parse_template("Stop it", {}))
    undo = Phrase(IntentKind.UNDO, parse_template("undo", {}))
    assert GrammarPack("en", (undo, stop)).controls == (
        ControlPhrase(IntentKind.STOP, ("stop", "it")),
    )


def test_the_builtin_pack_holds_only_the_control_phrases() -> None:
    assert BUILTIN_PACK.language == BUILTIN_LANGUAGE
    assert {phrase.kind for phrase in BUILTIN_PACK.phrases} == {
        IntentKind.STOP,
        IntentKind.CANCEL,
        IntentKind.PANIC,
    }
    assert {control.words for control in BUILTIN_PACK.controls} == {
        ("stop",),
        ("cancel",),
        ("panic",),
        ("emergency", "stop"),
    }
