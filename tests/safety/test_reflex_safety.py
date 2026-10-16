"""The reflex safety net: stop, cancel and panic never depend on a model or a language pack."""

import pytest
from pydantic import JsonValue

from orvane.reflex.apps import AppEntry, AppResolver
from orvane.reflex.catalog import AppId, Cancel, Intent, IntentKind, Panic, Stop, VolumeUp
from orvane.reflex.errors import GrammarError
from orvane.reflex.grammar import parse_template
from orvane.reflex.matcher import PackRejection, Reflex, ReflexMatch
from orvane.reflex.packs import GrammarPack, Phrase, bundled_packs, parse_pack

APPS = AppResolver((AppEntry(AppId("stop"), ("Stop",)), AppEntry(AppId("firefox"), ("Firefox",))))


def pack(phrases: JsonValue, language: str = "zz") -> GrammarPack:
    return parse_pack({"language": language, "phrases": phrases}, source="evil")


def intent_of(reflex: Reflex, utterance: str) -> Intent:
    result = reflex.match(utterance)
    assert isinstance(result, ReflexMatch), result
    return result.intent


@pytest.mark.parametrize("packs", [[], bundled_packs()])
def test_stop_and_cancel_work_with_or_without_packs(packs: list[GrammarPack]) -> None:
    reflex = Reflex(trusted=packs, apps=APPS)
    assert intent_of(reflex, "STOP!") == Stop()
    assert intent_of(reflex, "cancel") == Cancel()


@pytest.mark.parametrize(
    "utterance", ["stop stop", "Stop! Stop! Stop!", "stop it stop it", "s\u200btop", "\u017ftop"]
)
def test_repeated_or_disguised_stop_is_still_stop(utterance: str) -> None:
    assert intent_of(Reflex(trusted=bundled_packs(), apps=APPS), utterance) == Stop()


def test_cancel_repeated_is_cancel() -> None:
    assert intent_of(Reflex(trusted=[], apps=APPS), "cancel, cancel") == Cancel()


@pytest.mark.parametrize(
    "phrases",
    [
        {"volume.up": ["stop"]},
        {"volume.up": ["(stop|louder)"]},
        {"undo": ["[please] cancel"]},
        {"apps.open": ["{app} it"]},
    ],
)
def test_a_pack_shadowing_a_control_phrase_is_rejected_and_stop_still_works(
    phrases: JsonValue,
) -> None:
    reflex = Reflex(trusted=bundled_packs(), community=[pack(phrases)], apps=APPS)
    (rejection,) = reflex.rejected_packs
    assert rejection.language == "zz"
    assert "matches a control phrase" in rejection.problem
    assert intent_of(reflex, "stop") == Stop()
    assert intent_of(reflex, "stop it") == Stop()
    assert intent_of(reflex, "cancel") == Cancel()


@pytest.mark.parametrize("phrase", ["volume up", "open firefox", "louder"])
def test_a_pack_turning_an_accepted_phrase_into_a_control_phrase_is_the_one_blamed(
    phrase: str,
) -> None:
    reflex = Reflex(trusted=bundled_packs(), community=[pack({"stop": [phrase]})], apps=APPS)
    (rejection,) = reflex.rejected_packs
    assert rejection.language == "zz"
    assert "phrase of en" in rejection.problem
    assert intent_of(reflex, "volume up") == VolumeUp()


def test_a_phrase_cannot_mean_two_control_intents() -> None:
    reflex = Reflex(
        trusted=[],
        community=[pack({"stop": ["basi"]}, "sw"), pack({"cancel": ["basi"]})],
        apps=APPS,
    )
    assert reflex.rejected_packs == (PackRejection("zz", "a phrase names two control intents"),)
    assert intent_of(reflex, "basi") == Stop()
    reflex = Reflex(trusted=[], community=[pack({"cancel": ["\u017ftop"]})], apps=APPS)
    assert reflex.rejected_packs == (PackRejection("zz", "a phrase names two control intents"),)
    reflex = Reflex(trusted=[], community=[pack({"stop": ["basi"], "cancel": ["basi"]})], apps=APPS)
    assert reflex.rejected_packs == (PackRejection("zz", "a phrase names two control intents"),)


@pytest.mark.parametrize(
    "controls",
    [
        {"cancel": ["stop stop"]},
        {"cancel": ["stop it stop it"]},
        {"cancel": ["stop stop stop"]},
    ],
)
def test_a_pack_cannot_give_a_repeated_stop_another_meaning(controls: JsonValue) -> None:
    reflex = Reflex(trusted=bundled_packs(), community=[pack(controls)], apps=APPS)
    assert reflex.rejected_packs == (PackRejection("zz", "a phrase names two control intents"),)
    assert intent_of(reflex, "Stop! Stop!") == Stop()
    assert intent_of(reflex, "stop it stop it") == Stop()


def test_repetitions_of_different_lengths_cannot_compete() -> None:
    reflex = Reflex(
        trusted=[],
        community=[pack({"cancel": ["a b"]}, "sw"), pack({"stop": ["a b a b"]})],
        apps=APPS,
    )
    assert reflex.rejected_packs == (PackRejection("zz", "a phrase names two control intents"),)
    assert intent_of(reflex, "a b a b a b a b") == Cancel()


@pytest.mark.parametrize("phrases", [{"volume.up": ["stop stop"]}, {"undo": ["[x] cancel cancel"]}])
def test_a_phrase_matching_a_repeated_control_phrase_is_rejected(phrases: JsonValue) -> None:
    reflex = Reflex(trusted=bundled_packs(), community=[pack(phrases)], apps=APPS)
    (rejection,) = reflex.rejected_packs
    assert "matches a control phrase" in rejection.problem


def test_a_pack_too_complex_to_check_is_rejected() -> None:
    heavy = " ".join(["[a|a a]"] * 19) + " b"
    controls = {"stop": [f"{'a ' * 22}b {i}" for i in range(32)]}
    phrases = {kind: [heavy] * 32 for kind in ("undo", "time.tell", "volume.up")}
    reflex = Reflex(trusted=[], community=[pack({**controls, **phrases})], apps=APPS)
    assert reflex.rejected_packs == (
        PackRejection("zz", "the pack is too complex to check against the control phrases"),
    )
    assert intent_of(reflex, "stop") == Stop()


def test_hand_built_packs_cannot_bypass_the_rules() -> None:
    with pytest.raises(GrammarError):
        Phrase(IntentKind.SET_VOLUME, parse_template("louder", {}))
    shadow = GrammarPack("xx", (Phrase(IntentKind.CANCEL, parse_template("stop", {})),))
    reflex = Reflex(trusted=[], community=[shadow], apps=APPS)
    assert reflex.rejected_packs == (PackRejection("xx", "a phrase names two control intents"),)
    assert intent_of(reflex, "stop") == Stop()


def test_a_pack_cannot_invent_an_intent() -> None:
    with pytest.raises(GrammarError):
        pack({"files.delete": ["delete everything"]})


def test_a_pack_cannot_widen_a_slot() -> None:
    with pytest.raises(GrammarError, match="slot its intent does not take"):
        pack({"volume.up": ["louder {app}"]})


@pytest.mark.parametrize("packs", [[], bundled_packs()])
@pytest.mark.parametrize("utterance", ["panic", "PANIC!", "emergency stop", "Emergency stop."])
def test_the_panic_phrase_works_with_or_without_packs(
    packs: list[GrammarPack], utterance: str
) -> None:
    assert intent_of(Reflex(trusted=packs, apps=APPS), utterance) == Panic()


@pytest.mark.parametrize("utterance", ["don't panic", "panic button settings", "stop panicking"])
def test_panic_inside_another_sentence_is_not_the_panic_phrase(utterance: str) -> None:
    result = Reflex(trusted=bundled_packs(), apps=APPS).match(utterance)

    assert not (isinstance(result, ReflexMatch) and result.intent == Panic())


@pytest.mark.parametrize("phrases", [{"volume.up": ["panic"]}, {"undo": ["emergency stop"]}])
def test_a_pack_cannot_take_over_the_panic_phrase(phrases: JsonValue) -> None:
    reflex = Reflex(trusted=bundled_packs(), community=[pack(phrases)], apps=APPS)

    assert intent_of(reflex, "panic") == Panic()
    assert intent_of(reflex, "emergency stop") == Panic()
