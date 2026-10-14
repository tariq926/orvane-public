import pytest

from orvane.reflex.apps import (
    MAX_ALIASES,
    MAX_APPS,
    MAX_NAME_CHARS,
    AppEntry,
    AppResolutionFailure,
    AppResolver,
    ResolvedApp,
)
from orvane.reflex.catalog import AppId
from orvane.reflex.normalize import tokenize

FIREFOX = AppEntry(AppId("firefox"), ("Firefox Web Browser", "Firefox"))
TERMINAL = AppEntry(AppId("org.gnome.Terminal"), ("Terminal",))
CODE = AppEntry(AppId("code"), ("Visual Studio Code",))
APPS = (FIREFOX, TERMINAL, CODE)


def resolve(resolver: AppResolver, phrase: str) -> object:
    return resolver.resolve(tokenize(phrase))


def test_an_exact_name_resolves_whatever_its_spelling() -> None:
    resolver = AppResolver(APPS)
    assert resolve(resolver, "terminal") == ResolvedApp(TERMINAL.app_id)
    assert resolve(resolver, "VISUAL studio code") == ResolvedApp(CODE.app_id)


def test_an_alias_resolves_to_its_app_and_beats_names() -> None:
    other = AppEntry(AppId("org.gnome.TextEditor"), ("My Editor",))
    resolver = AppResolver((*APPS, other), {"My Editor": CODE.app_id})
    assert resolve(resolver, "my editor") == ResolvedApp(CODE.app_id)


def test_an_alias_to_an_app_that_is_not_installed_is_unknown() -> None:
    resolver = AppResolver(APPS, {"my mail": AppId("thunderbird")})
    assert resolve(resolver, "my mail") is AppResolutionFailure.UNKNOWN


def test_a_close_misspelling_resolves() -> None:
    resolver = AppResolver(APPS)
    assert resolve(resolver, "firefox web browsr") == ResolvedApp(FIREFOX.app_id)


def test_a_distant_name_is_unknown() -> None:
    resolver = AppResolver(APPS)
    assert resolve(resolver, "spotify") is AppResolutionFailure.UNKNOWN
    assert resolve(resolver, "studio") is AppResolutionFailure.UNKNOWN


def test_any_of_an_apps_names_resolves_it() -> None:
    resolver = AppResolver(APPS)
    assert resolve(resolver, "firefox") == ResolvedApp(FIREFOX.app_id)
    assert resolve(resolver, "firefox web browser") == ResolvedApp(FIREFOX.app_id)


def test_names_of_one_app_never_make_it_ambiguous() -> None:
    resolver = AppResolver((AppEntry(AppId("one"), ("Photo Editor", "Photo Editors")),))
    assert resolve(resolver, "photo editorz") == ResolvedApp(AppId("one"))


def test_a_fuzzy_match_without_a_clear_lead_is_ambiguous() -> None:
    resolver = AppResolver(
        (AppEntry(AppId("one"), ("Photo Editor",)), AppEntry(AppId("two"), ("Photo Editors",)))
    )
    assert resolve(resolver, "photo editorz") is AppResolutionFailure.AMBIGUOUS


def test_a_fuzzy_match_with_a_clear_lead_resolves() -> None:
    resolver = AppResolver(
        (AppEntry(AppId("one"), ("Photo Editor",)), AppEntry(AppId("two"), ("Video Player",)))
    )
    assert resolve(resolver, "photo editr") == ResolvedApp(AppId("one"))


def test_two_apps_with_the_same_name_are_ambiguous() -> None:
    resolver = AppResolver((TERMINAL, AppEntry(AppId("xterm"), ("terminal",))))
    assert resolve(resolver, "terminal") is AppResolutionFailure.AMBIGUOUS


def test_no_apps_resolves_nothing() -> None:
    assert resolve(AppResolver(), "terminal") is AppResolutionFailure.UNKNOWN


def test_duplicate_app_ids_are_refused() -> None:
    with pytest.raises(ValueError, match="unique"):
        AppResolver((TERMINAL, AppEntry(TERMINAL.app_id, ("Console",))))


def test_aliases_with_the_same_words_for_different_apps_are_refused() -> None:
    with pytest.raises(ValueError, match="different apps"):
        AppResolver(APPS, {"my editor": CODE.app_id, "My  Editor!": TERMINAL.app_id})


def test_aliases_with_the_same_words_for_the_same_app_are_merged() -> None:
    resolver = AppResolver(APPS, {"my editor": CODE.app_id, "My Editor": CODE.app_id})
    assert resolve(resolver, "my editor") == ResolvedApp(CODE.app_id)


def test_too_many_apps_or_aliases_are_refused() -> None:
    apps = tuple(AppEntry(AppId(f"app{i}"), (f"app {i}",)) for i in range(MAX_APPS + 1))
    with pytest.raises(ValueError, match="at most 2048 apps"):
        AppResolver(apps)
    aliases = {f"alias {i}": CODE.app_id for i in range(MAX_ALIASES + 1)}
    with pytest.raises(ValueError, match="at most 512 aliases"):
        AppResolver(APPS, aliases)


@pytest.mark.parametrize(
    ("name", "problem"),
    [
        ("", "1 to 8 words"),
        ("?!", "1 to 8 words"),
        ("a b c d e f g h i", "1 to 8 words"),
        ("x" * (MAX_NAME_CHARS + 1), "at most 128 characters"),
    ],
)
def test_unusable_app_names_and_aliases_are_refused(name: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        AppEntry(AppId("a"), (name,))
    with pytest.raises(ValueError, match=problem):
        AppResolver(APPS, {name: CODE.app_id})


def test_an_app_needs_one_to_eight_names() -> None:
    with pytest.raises(ValueError, match="1 to 8 names"):
        AppEntry(AppId("a"), ())
    with pytest.raises(ValueError, match="1 to 8 names"):
        AppEntry(AppId("a"), tuple(f"name {i}" for i in range(9)))


def test_a_single_string_is_not_mistaken_for_several_names() -> None:
    with pytest.raises(TypeError, match="tuple"):
        AppEntry(AppId("a"), "Terminal")
