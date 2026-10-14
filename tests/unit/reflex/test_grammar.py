import pytest

from orvane.reflex.catalog import SlotType
from orvane.reflex.errors import GrammarError
from orvane.reflex.grammar import (
    MAX_ALTERNATIVES,
    MAX_ELEMENTS,
    MAX_TEMPLATE_CHARS,
    parse_template,
)
from orvane.reflex.normalize import MAX_TOKENS, tokenize

NO_SLOTS: dict[str, SlotType] = {}
LEVEL = {"level": SlotType.PERCENT}
APP = {"app": SlotType.APP}


def matches(template: str, utterance: str, slots: dict[str, SlotType] = NO_SLOTS) -> bool:
    return bool(parse_template(template, slots).readings(tokenize(utterance)))


def test_words_match_normalised_tokens() -> None:
    assert matches("Volume Up", "volume up")
    assert matches("what's the time", "WHATS the time?")
    assert not matches("volume up", "volume")
    assert not matches("volume up", "volume up now")
    assert not matches("volume up", "up volume")


def test_an_optional_group_matches_one_alternative_or_nothing() -> None:
    template = "undo [that|the last thing]"
    assert matches(template, "undo")
    assert matches(template, "undo that")
    assert matches(template, "undo the last thing")
    assert not matches(template, "undo the")
    assert not matches(template, "undo that that")


def test_a_choice_group_matches_exactly_one_alternative() -> None:
    template = "(raise|turn up) the volume"
    assert matches(template, "raise the volume")
    assert matches(template, "turn up the volume")
    assert not matches(template, "the volume")


def test_a_slot_captures_its_words() -> None:
    template = parse_template("set volume to {level} [percent]", LEVEL)
    assert template.readings(tokenize("set volume to 50 percent")) == {(("level", ("50",)),)}
    assert template.readings(tokenize("set volume to 50%")) == {(("level", ("50%",)),)}
    assert template.readings(tokenize("set volume to fifty five")) == frozenset()


def test_an_app_slot_spans_one_to_four_words_and_returns_every_reading() -> None:
    template = parse_template("open {app} [app]", APP)
    assert template.readings(tokenize("open terminal app")) == {
        (("app", ("terminal",)),),
        (("app", ("terminal", "app")),),
    }
    assert template.readings(tokenize("open a b c d")) == {(("app", ("a", "b", "c", "d")),)}
    assert template.readings(tokenize("open a b c d e")) == frozenset()


def test_identical_readings_from_different_paths_are_merged() -> None:
    template = parse_template("mute [the] [the]", NO_SLOTS)
    assert template.readings(tokenize("mute the")) == {()}


def test_plain_templates_are_only_words() -> None:
    assert parse_template("stop it", NO_SLOTS).is_plain
    assert not parse_template("stop [it]", NO_SLOTS).is_plain
    assert not parse_template("open {app}", APP).is_plain


def test_a_template_that_would_be_exponential_without_memoisation_is_fast() -> None:
    groups = (MAX_TEMPLATE_CHARS - 2) // len("[a|a a] ")
    template = parse_template(" ".join(["[a|a a]"] * groups) + " b", NO_SLOTS)
    assert template.readings(tokenize(" ".join(["a"] * (MAX_TOKENS - 1)))) == frozenset()


@pytest.mark.parametrize(
    ("template", "slots", "problem"),
    [
        ("", NO_SLOTS, "1 to 160 characters"),
        ("a" * (MAX_TEMPLATE_CHARS + 1), NO_SLOTS, "1 to 160 characters"),
        ("[a", NO_SLOTS, "unbalanced brackets"),
        ("(a", NO_SLOTS, "unbalanced brackets"),
        ("a]", NO_SLOTS, "unbalanced brackets or a choice"),
        ("a | b", NO_SLOTS, "unbalanced brackets or a choice"),
        ("{level", LEVEL, "unbalanced braces"),
        ("a}", NO_SLOTS, "unbalanced brackets or a choice"),
        ("a [b (c)]", NO_SLOTS, "cannot nest"),
        ("a [b) c]", NO_SLOTS, "cannot nest"),
        ("a [b {level}]", LEVEL, "slots cannot be inside a group"),
        ("a [b|]", NO_SLOTS, "cannot be empty"),
        ("a ()", NO_SLOTS, "cannot be empty"),
        ("a [?|b]", NO_SLOTS, "cannot be empty"),
        ("a [" + "|".join("x" * (MAX_ALTERNATIVES + 1)) + "]", NO_SLOTS, "at most 16"),
        (" ".join(["a"] * (MAX_ELEMENTS + 1)), NO_SLOTS, "at most 24"),
        ("[a] [b]", NO_SLOTS, "at least one required word"),
        ("{app}", APP, "at least one required word"),
        ("?!", NO_SLOTS, "at least one required word"),
        ("set {volume}", LEVEL, "slot its intent does not take"),
        ("set {level} {level}", LEVEL, "slot twice"),
        ("set volume", LEVEL, "does not use the slots ['level']"),
    ],
)
def test_malformed_templates_are_refused(
    template: str, slots: dict[str, SlotType], problem: str
) -> None:
    with pytest.raises(GrammarError, match=problem.replace("[", r"\[").replace("]", r"\]")):
        parse_template(template, slots)


def test_errors_never_quote_the_template() -> None:
    with pytest.raises(GrammarError) as caught:
        parse_template("SECRET-WORD {unknownslot}", NO_SLOTS)
    assert "SECRET" not in str(caught.value)
    assert "unknownslot" not in str(caught.value)
