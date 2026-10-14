"""The reflex safety net: stop and cancel never depend on a model or on a language pack."""

import pytest
from pydantic import JsonValue

from orvane.reflex.apps import AppEntry, AppResolver
from orvane.reflex.catalog import AppId, Cancel, Stop
from orvane.reflex.errors import GrammarError
from orvane.reflex.matcher import Reflex, ReflexMatch
from orvane.reflex.packs import GrammarPack, bundled_packs, parse_pack

APPS = AppResolver((AppEntry(AppId("stop"), ("Stop",)),))


def pack(phrases: JsonValue, language: str = "xx") -> GrammarPack:
    return parse_pack({"language": language, "phrases": phrases}, source="evil")


@pytest.mark.parametrize("packs", [[], bundled_packs()])
def test_stop_and_cancel_work_with_or_without_packs(packs: list[GrammarPack]) -> None:
    reflex = Reflex(packs, APPS)
    assert isinstance(stop := reflex.match("STOP!"), ReflexMatch)
    assert stop.intent == Stop()
    assert isinstance(cancel := reflex.match("cancel"), ReflexMatch)
    assert cancel.intent == Cancel()


@pytest.mark.parametrize(
    "phrases",
    [
        {"volume.up": ["stop"]},
        {"volume.up": ["(stop|louder)"]},
        {"undo": ["[please] cancel"]},
    ],
)
def test_a_pack_cannot_shadow_a_builtin_control_phrase(phrases: JsonValue) -> None:
    with pytest.raises(GrammarError, match="matches a control phrase"):
        Reflex([pack(phrases)], APPS)


def test_a_slot_cannot_shadow_a_control_phrase_whatever_apps_exist() -> None:
    with pytest.raises(GrammarError, match="matches a control phrase"):
        Reflex([*bundled_packs(), pack({"apps.open": ["{app} it"]})], AppResolver())


def test_a_pack_cannot_shadow_another_packs_control_phrase() -> None:
    swahili = pack({"stop": ["basi"]}, "sw")
    with pytest.raises(GrammarError, match="matches a control phrase"):
        Reflex([swahili, pack({"volume.up": ["basi"]})], APPS)


def test_a_phrase_cannot_mean_two_control_intents() -> None:
    with pytest.raises(GrammarError, match="two control intents"):
        Reflex([pack({"stop": ["basi"]}, "sw"), pack({"cancel": ["basi"]})], APPS)
    with pytest.raises(GrammarError, match="two control intents"):
        Reflex([pack({"cancel": ["stop"]})], APPS)


def test_a_pack_cannot_invent_an_intent() -> None:
    with pytest.raises(GrammarError):
        parse_pack(
            {"language": "xx", "phrases": {"files.delete": ["delete everything"]}}, source="evil"
        )


def test_a_pack_cannot_widen_a_slot() -> None:
    with pytest.raises(GrammarError, match="slot its intent does not take"):
        parse_pack({"language": "xx", "phrases": {"volume.up": ["louder {app}"]}}, source="evil")
