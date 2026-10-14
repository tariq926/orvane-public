import pytest
from pydantic import JsonValue

from orvane.reflex.apps import AppEntry, AppResolver
from orvane.reflex.catalog import (
    AppId,
    Cancel,
    Intent,
    Mute,
    OpenApp,
    Percent,
    SetVolume,
    Stop,
    TellTime,
    Undo,
    Unmute,
    VolumeDown,
    VolumeUp,
)
from orvane.reflex.errors import GrammarError
from orvane.reflex.matcher import MAX_PACKS, Reflex, ReflexMatch, Unmatched, UnmatchedReason
from orvane.reflex.normalize import MAX_UTTERANCE_CHARS
from orvane.reflex.packs import BUILTIN_LANGUAGE, GrammarPack, bundled_packs, parse_pack

FIREFOX = AppEntry(AppId("firefox"), ("Firefox Web Browser", "Firefox"))
TERMINAL = AppEntry(AppId("org.gnome.Terminal"), ("Terminal",))
CODE = AppEntry(AppId("code"), ("Visual Studio Code",))
APPS = AppResolver((FIREFOX, TERMINAL, CODE), {"my editor": CODE.app_id})


def pack(phrases: JsonValue, language: str = "xx") -> GrammarPack:
    return parse_pack({"language": language, "phrases": phrases}, source="test")


@pytest.fixture(scope="module")
def english() -> Reflex:
    return Reflex(bundled_packs(), APPS)


@pytest.mark.parametrize(
    ("utterance", "intent"),
    [
        ("stop", Stop()),
        ("Stop it!", Stop()),
        ("stop talking", Stop()),
        ("be quiet", Stop()),
        ("cancel", Cancel()),
        ("never mind", Cancel()),
        ("undo", Undo()),
        ("undo that", Undo()),
        ("undo the last action", Undo()),
        ("take that back", Undo()),
        ("what time is it", TellTime()),
        ("What's the time right now?", TellTime()),
        ("tell me the time", TellTime()),
        ("set the volume to 50%", SetVolume(Percent(50))),
        ("set volume to 0 percent", SetVolume(Percent(0))),
        ("turn volume to 100", SetVolume(Percent(100))),
        ("volume 30", SetVolume(Percent(30))),
        ("volume up", VolumeUp()),
        ("turn up the volume", VolumeUp()),
        ("louder", VolumeUp()),
        ("lower the volume", VolumeDown()),
        ("turn it down", VolumeDown()),
        ("mute", Mute()),
        ("mute the sound", Mute()),
        ("unmute audio", Unmute()),
        ("open firefox", OpenApp(FIREFOX.app_id)),
        ("open the terminal app", OpenApp(TERMINAL.app_id)),
        ("launch visual studio code", OpenApp(CODE.app_id)),
        ("open my editor", OpenApp(CODE.app_id)),
        ("start firefox web browsr", OpenApp(FIREFOX.app_id)),
    ],
)
def test_english_commands_are_recognised(english: Reflex, utterance: str, intent: Intent) -> None:
    result = english.match(utterance)
    assert isinstance(result, ReflexMatch)
    assert result.intent == intent


def test_a_match_names_the_languages_whose_phrases_matched(english: Reflex) -> None:
    assert english.match("stop") == ReflexMatch(Stop(), frozenset({BUILTIN_LANGUAGE}))
    assert english.match("stop it") == ReflexMatch(Stop(), frozenset({"en"}))


@pytest.mark.parametrize(
    "utterance",
    [
        "",
        "?!",
        "please stop",
        "volume 101",
        "volume 1000",
        "set the volume to loud",
        "open spotify",
        "undo that that",
        "what is the weather",
        "make a folder on my desktop called orvane test",
    ],
)
def test_anything_else_falls_through(english: Reflex, utterance: str) -> None:
    assert english.match(utterance) == Unmatched(UnmatchedReason.NO_MATCH)


def test_an_over_long_utterance_falls_through(english: Reflex) -> None:
    assert english.match("stop " * MAX_UTTERANCE_CHARS) == Unmatched(UnmatchedReason.TOO_LONG)
    assert english.match("stop " * 40) == Unmatched(UnmatchedReason.TOO_LONG)


def test_two_intents_for_one_utterance_are_ambiguous() -> None:
    reflex = Reflex([pack({"volume.up": ["boost"]}), pack({"volume.down": ["boost"]}, "yy")], APPS)
    assert reflex.match("boost") == Unmatched(UnmatchedReason.AMBIGUOUS)


def test_two_slot_readings_with_different_meanings_are_ambiguous() -> None:
    apps = AppResolver(
        (AppEntry(AppId("notes"), ("Notes",)), AppEntry(AppId("notes-app"), ("Notes App",)))
    )
    reflex = Reflex(bundled_packs(), apps)
    assert reflex.match("open notes app") == Unmatched(UnmatchedReason.AMBIGUOUS)


def test_an_ambiguous_app_name_is_ambiguous() -> None:
    apps = AppResolver(
        (AppEntry(AppId("one"), ("Photo Editor",)), AppEntry(AppId("two"), ("Photo Editors",)))
    )
    reflex = Reflex(bundled_packs(), apps)
    assert reflex.match("open photo editorz") == Unmatched(UnmatchedReason.AMBIGUOUS)


def test_the_same_intent_from_several_packs_is_one_match() -> None:
    reflex = Reflex([pack({"volume.up": ["boost"]}), pack({"volume.up": ["boost"]}, "yy")], APPS)
    assert reflex.match("boost") == ReflexMatch(VolumeUp(), frozenset({"xx", "yy"}))


def test_packs_in_different_languages_are_matched_together() -> None:
    swahili = pack({"volume.up": ["ongeza sauti"], "apps.open": ["fungua {app}"]}, "sw")
    reflex = Reflex([*bundled_packs(), swahili], APPS)
    assert reflex.match("ongeza sauti") == ReflexMatch(VolumeUp(), frozenset({"sw"}))
    assert reflex.match("fungua firefox") == ReflexMatch(OpenApp(FIREFOX.app_id), frozenset({"sw"}))
    assert reflex.match("volume up") == ReflexMatch(VolumeUp(), frozenset({"en"}))


def test_packs_sharing_a_language_are_refused() -> None:
    with pytest.raises(GrammarError, match="share a language"):
        Reflex([pack({"undo": ["undo"]}), pack({"undo": ["revert"]})], APPS)
    with pytest.raises(GrammarError, match="share a language"):
        Reflex([pack({"undo": ["undo"]}, BUILTIN_LANGUAGE)], APPS)


def test_too_many_packs_are_refused() -> None:
    packs = [pack({"undo": ["undo"]}, f"x{chr(97 + i)}") for i in range(MAX_PACKS + 1)]
    with pytest.raises(GrammarError, match="at most 8 language packs"):
        Reflex(packs, APPS)
