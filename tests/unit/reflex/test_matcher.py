import hashlib
import itertools
import string

import pytest
from assertions import assert_unchained
from pydantic import JsonValue

from orvane.reflex.apps import MAX_APPS, MAX_NAMES_PER_APP, AppEntry, AppResolver
from orvane.reflex.catalog import (
    AppId,
    Cancel,
    CloseApp,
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
from orvane.reflex.grammar import MAX_TEMPLATE_CHARS
from orvane.reflex.matcher import (
    MAX_PACKS,
    PackRejection,
    Reflex,
    ReflexMatch,
    Unmatched,
    UnmatchedReason,
)
from orvane.reflex.normalize import MAX_UTTERANCE_CHARS
from orvane.reflex.packs import (
    BUILTIN_LANGUAGE,
    MAX_TEMPLATES_PER_INTENT,
    GrammarPack,
    bundled_packs,
    parse_pack,
)

FIREFOX = AppEntry(AppId("firefox"), ("Firefox Web Browser", "Firefox"))
TERMINAL = AppEntry(AppId("org.gnome.Terminal"), ("Terminal",))
CODE = AppEntry(AppId("code"), ("Visual Studio Code",))
APPS = AppResolver((FIREFOX, TERMINAL, CODE), {"my editor": CODE.app_id})


def pack(phrases: JsonValue, language: str = "xx") -> GrammarPack:
    return parse_pack({"language": language, "phrases": phrases}, source="test")


@pytest.fixture(scope="module")
def english() -> Reflex:
    return Reflex(trusted=bundled_packs(), apps=APPS)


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
        ("set the volume to 50 %", SetVolume(Percent(50))),
        ("volume \u0665\u0660", SetVolume(Percent(50))),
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
        ("close firefox", CloseApp(FIREFOX.app_id)),
        ("quit the terminal app", CloseApp(TERMINAL.app_id)),
        ("exit visual studio code", CloseApp(CODE.app_id)),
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
        "volume 5\u0660",
        "volume 50.5",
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
    assert english.match("volume " * 40) == Unmatched(UnmatchedReason.TOO_LONG)


def test_utterances_needing_more_work_than_the_budget_fall_through() -> None:
    groups = (MAX_TEMPLATE_CHARS - 2) // len("[a|a a] ")
    heavy = " ".join(["[a|a a]"] * groups) + " b"
    utterance = "a " * 30 + "b"
    light = Reflex(trusted=[], community=[pack({"undo": [heavy]})], apps=APPS)
    assert light.match(utterance) == ReflexMatch(Undo(), frozenset({"xx"}))
    kinds = ("undo", "time.tell", "volume.up")
    loaded = Reflex(
        trusted=[],
        community=[pack({kind: [heavy] * MAX_TEMPLATES_PER_INTENT for kind in kinds})],
        apps=APPS,
    )
    assert loaded.match(utterance) == Unmatched(UnmatchedReason.TOO_COMPLEX)
    assert loaded.match("stop") == ReflexMatch(Stop(), frozenset({BUILTIN_LANGUAGE}))


def full_catalog(*apps: AppEntry) -> AppResolver:
    """`apps` plus filler up to the catalog limit, with names as long as real desktops' apps."""
    words = (
        "Disks",
        "Rhythmbox",
        "Screenshot",
        "Characters",
        "Backups",
        "Transmission",
        "Remmina",
        "Shotwell",
        "Cheese",
        "Inkscape",
        "Audacity",
        "Blender",
        "Krita",
        "Evolution",
    )
    phrases = (" ".join(names) for names in itertools.permutations(words, 3))
    filler = tuple(
        AppEntry(AppId(f"filler{i}"), (phrase, f"{phrase.split()[0]} {i}"))
        for i, phrase in zip(range(MAX_APPS - len(apps)), phrases, strict=False)
    )
    return AppResolver((*apps, *filler))


@pytest.mark.parametrize(
    ("utterance", "app"),
    [
        ("open the firefox app", "firefox"),
        ("launch firefox web browsr", "firefox"),
        ("launch the visual studio code app", "code"),
        ("start visual studio cod", "code"),
        ("open the libreoffice impres app", "impress"),
        ("open the thunderbird mial app", "thunderbird"),
        ("start the libreoffice impress app", "impress"),
    ],
)
def test_ordinary_commands_resolve_at_the_catalog_limit(utterance: str, app: str) -> None:
    """A misspelled "open the X Y app" needs four fuzzy spans, the most an app command needs."""
    apps = full_catalog(
        AppEntry(AppId("firefox"), ("Firefox Web Browser", "Firefox")),
        AppEntry(AppId("code"), ("Visual Studio Code", "Code")),
        AppEntry(AppId("impress"), ("LibreOffice Impress", "Impress")),
        AppEntry(AppId("thunderbird"), ("Thunderbird Mail", "Thunderbird")),
    )
    reflex = Reflex(trusted=bundled_packs(), apps=apps)
    assert reflex.match(utterance) == ReflexMatch(OpenApp(AppId(app)), frozenset({"en"}))


def test_misspelled_commands_resolve_when_names_cluster_at_the_spoken_length() -> None:
    """Length buckets skip nothing here; the character-count bound must keep the work down."""

    def word(seed: str) -> str:
        """Nine to eleven letters spread like random text, the same on every run."""
        digest = hashlib.blake2b(seed.encode()).digest()
        return "".join(string.ascii_lowercase[byte % 26] for byte in digest[: 9 + digest[-1] % 3])

    known = (
        AppEntry(AppId("impress"), ("LibreOffice Impress", "Impress")),
        AppEntry(AppId("thunderbird"), ("Thunderbird Mail", "Thunderbird")),
    )
    filler = tuple(
        AppEntry(
            AppId(f"filler{i}"),
            tuple(f"{word(f'{i}{k}a')} {word(f'{i}{k}b')}" for k in range(MAX_NAMES_PER_APP)),
        )
        for i in range(MAX_APPS - len(known))
    )
    reflex = Reflex(trusted=bundled_packs(), apps=AppResolver((*known, *filler)))
    for utterance, app in (
        ("open the libreoffice impres app", "impress"),
        ("open the thunderbird mial app", "thunderbird"),
    ):
        assert reflex.match(utterance) == ReflexMatch(OpenApp(AppId(app)), frozenset({"en"}))


def test_a_catalog_of_near_identical_names_falls_through_when_over_budget() -> None:
    apps = AppResolver(
        tuple(
            AppEntry(AppId(f"a{i}"), tuple(f"visual studio code {i:04d}{k}" for k in "ab"))
            for i in range(MAX_APPS)
        )
    )
    reflex = Reflex(trusted=bundled_packs(), apps=apps)
    utterance = "launch the visual studio code app"
    assert reflex.match(utterance) == Unmatched(UnmatchedReason.TOO_COMPLEX)


def test_an_exact_reading_and_a_fuzzy_reading_naming_different_apps_are_ambiguous() -> None:
    apps = AppResolver(
        (AppEntry(AppId("notes"), ("Notes",)), AppEntry(AppId("notesapps"), ("Notes Apps",)))
    )
    reflex = Reflex(trusted=bundled_packs(), apps=apps)
    assert reflex.match("open notes app") == Unmatched(UnmatchedReason.AMBIGUOUS)


def test_a_pack_cannot_redirect_an_app_by_resolving_exactly() -> None:
    apps = AppResolver(
        (AppEntry(AppId("one"), ("Photo Editor",)), AppEntry(AppId("photo"), ("Photo",)))
    )
    english = Reflex(trusted=bundled_packs(), apps=apps)
    assert english.match("open photo editr") == ReflexMatch(
        OpenApp(AppId("one")), frozenset({"en"})
    )
    hostile = pack({"apps.open": ["open {app} editr"]})
    reflex = Reflex(trusted=bundled_packs(), community=[hostile], apps=apps)
    assert reflex.match("open photo editr") == Unmatched(UnmatchedReason.AMBIGUOUS)


def test_two_intents_for_one_utterance_are_ambiguous() -> None:
    reflex = Reflex(
        trusted=[],
        community=[pack({"volume.up": ["boost"]}), pack({"volume.down": ["boost"]}, "yy")],
        apps=APPS,
    )
    assert reflex.match("boost") == Unmatched(UnmatchedReason.AMBIGUOUS)


def test_two_slot_readings_with_different_meanings_are_ambiguous() -> None:
    apps = AppResolver(
        (AppEntry(AppId("notes"), ("Notes",)), AppEntry(AppId("notes-app"), ("Notes App",)))
    )
    reflex = Reflex(trusted=bundled_packs(), apps=apps)
    assert reflex.match("open notes app") == Unmatched(UnmatchedReason.AMBIGUOUS)


def test_an_ambiguous_app_name_is_ambiguous() -> None:
    apps = AppResolver(
        (AppEntry(AppId("one"), ("Photo Editor",)), AppEntry(AppId("two"), ("Photo Editors",)))
    )
    reflex = Reflex(trusted=bundled_packs(), apps=apps)
    assert reflex.match("open photo editorz") == Unmatched(UnmatchedReason.AMBIGUOUS)


def test_the_same_intent_from_several_packs_is_one_match() -> None:
    reflex = Reflex(
        trusted=[],
        community=[pack({"volume.up": ["boost"]}), pack({"volume.up": ["boost"]}, "yy")],
        apps=APPS,
    )
    assert reflex.match("boost") == ReflexMatch(VolumeUp(), frozenset({"xx", "yy"}))


def test_packs_in_different_languages_are_matched_together() -> None:
    swahili = pack({"volume.up": ["ongeza sauti"], "apps.open": ["fungua {app}"]}, "sw")
    reflex = Reflex(trusted=bundled_packs(), community=[swahili], apps=APPS)
    assert reflex.match("ongeza sauti") == ReflexMatch(VolumeUp(), frozenset({"sw"}))
    assert reflex.match("fungua firefox") == ReflexMatch(OpenApp(FIREFOX.app_id), frozenset({"sw"}))
    assert reflex.match("volume up") == ReflexMatch(VolumeUp(), frozenset({"en"}))


def test_a_pack_repeating_a_language_is_left_out_and_reported() -> None:
    reflex = Reflex(
        trusted=[],
        community=[
            pack({"undo": ["undo"]}),
            pack({"undo": ["revert"]}),
            pack({"undo": ["x"]}, "und"),
        ],
        apps=APPS,
    )
    problem = "another pack already has this language"
    assert reflex.rejected_packs == (
        PackRejection("xx", problem),
        PackRejection(BUILTIN_LANGUAGE, problem),
    )
    assert isinstance(reflex.match("undo"), ReflexMatch)
    assert reflex.match("revert") == Unmatched(UnmatchedReason.NO_MATCH)


def test_packs_beyond_the_limit_are_left_out_and_reported() -> None:
    packs = [pack({"undo": [f"undo{i}"]}, f"x{chr(97 + i)}") for i in range(MAX_PACKS + 1)]
    reflex = Reflex(trusted=packs[:2], community=packs[2:], apps=APPS)
    assert reflex.rejected_packs == (
        PackRejection(f"x{chr(97 + MAX_PACKS)}", "at most 8 language packs can be loaded"),
    )
    assert isinstance(reflex.match(f"undo{MAX_PACKS - 1}"), ReflexMatch)
    assert reflex.match(f"undo{MAX_PACKS}") == Unmatched(UnmatchedReason.NO_MATCH)


def test_valid_packs_load_with_nothing_rejected(english: Reflex) -> None:
    assert english.rejected_packs == ()


def test_a_trusted_pack_that_fails_the_checks_is_a_defect_and_raises_naming_it() -> None:
    with pytest.raises(GrammarError, match=r"^xx: a volume\.up phrase matches a control phrase$"):
        Reflex(trusted=[pack({"volume.up": ["stop"]})], apps=APPS)
    packs = [pack({"undo": ["undo"]}, f"x{chr(97 + i)}") for i in range(MAX_PACKS + 1)]
    with pytest.raises(GrammarError, match=f"^xi: at most {MAX_PACKS} language packs") as caught:
        Reflex(trusted=packs, apps=APPS)
    assert_unchained(caught.value)


def test_a_community_pack_cannot_knock_out_a_trusted_pack() -> None:
    hostile = pack({"stop": ["volume up"]})
    reflex = Reflex(trusted=bundled_packs(), community=[hostile], apps=APPS)
    assert [rejection.language for rejection in reflex.rejected_packs] == ["xx"]
    assert reflex.match("volume up") == ReflexMatch(VolumeUp(), frozenset({"en"}))


def test_the_app_list_is_read_afresh_for_every_utterance() -> None:
    class Source:
        def __init__(self) -> None:
            self.resolver = AppResolver((FIREFOX,))

        def current(self) -> AppResolver:
            return self.resolver

    source = Source()
    reflex = Reflex(trusted=bundled_packs(), apps=source)
    assert reflex.match("open vlc") == Unmatched(UnmatchedReason.NO_MATCH)

    source.resolver = AppResolver((FIREFOX, AppEntry(AppId("vlc"), ("VLC media player", "vlc"))))

    assert reflex.match("open vlc") == ReflexMatch(OpenApp(AppId("vlc")), frozenset({"en"}))
