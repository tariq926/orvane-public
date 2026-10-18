import pytest

from orvane.reflex.apps import (
    MAX_ALIASES,
    MAX_APPS,
    MAX_NAME_CHARS,
    MAX_NAMES_PER_APP,
    SCORE_UNITS,
    AppEntry,
    AppResolutionFailure,
    AppResolver,
    ResolvedApp,
)
from orvane.reflex.budget import UTTERANCE_BUDGET, WorkBudget
from orvane.reflex.catalog import AppId
from orvane.reflex.errors import WorkBudgetExceededError
from orvane.reflex.normalize import tokenize
from orvane.reflex.similarity import (
    BOUND_UNITS,
    CALL_UNITS,
    COUNT_CHARS_PER_UNIT,
    COUNT_UNITS,
    ROW_UNITS,
)

FIREFOX = AppEntry(AppId("firefox"), ("Firefox Web Browser", "Firefox"))
TERMINAL = AppEntry(AppId("org.gnome.Terminal"), ("Terminal",))
CODE = AppEntry(AppId("code"), ("Visual Studio Code",))
APPS = (FIREFOX, TERMINAL, CODE)


def resolve(resolver: AppResolver, phrase: str) -> object:
    """Exact evidence first, then similarity, as the matcher does for a single span."""
    words = tokenize(phrase)
    exact = resolver.resolve_exact(words)
    if exact is not AppResolutionFailure.UNKNOWN:
        return exact
    return resolver.resolve_fuzzy(words, WorkBudget(UTTERANCE_BUDGET))


def test_an_exact_name_resolves_whatever_its_spelling() -> None:
    resolver = AppResolver(APPS)
    assert resolve(resolver, "terminal") == ResolvedApp(TERMINAL.app_id)
    assert resolve(resolver, "VISUAL studio code") == ResolvedApp(CODE.app_id)


def test_an_alias_resolves_to_its_app_and_beats_names() -> None:
    other = AppEntry(AppId("org.gnome.TextEditor"), ("My Editor",))
    resolver = AppResolver((*APPS, other), {"My Editor": CODE.app_id})
    assert resolve(resolver, "my editor") == ResolvedApp(CODE.app_id)


def test_an_alias_to_an_app_that_is_not_installed_is_unknown_even_if_a_name_matches() -> None:
    resolver = AppResolver(APPS, {"terminal": AppId("kitty")})
    assert resolver.resolve_exact(tokenize("terminal")) is AppResolutionFailure.UNKNOWN


def test_exact_resolution_never_uses_similarity() -> None:
    resolver = AppResolver(APPS)
    assert resolver.resolve_exact(tokenize("firefox web browsr")) is AppResolutionFailure.UNKNOWN


def test_fuzzy_resolution_spends_exactly_the_work_it_charges() -> None:
    resolver = AppResolver(APPS)
    probe = WorkBudget(UTTERANCE_BUDGET)
    assert resolver.resolve_fuzzy(tokenize("terminl"), probe) == ResolvedApp(TERMINAL.app_id)
    spent = UTTERANCE_BUDGET - probe.left
    exact = WorkBudget(spent)
    assert resolver.resolve_fuzzy(tokenize("terminl"), exact) == ResolvedApp(TERMINAL.app_id)
    assert exact.left == 0
    with pytest.raises(WorkBudgetExceededError):
        resolver.resolve_fuzzy(tokenize("terminl"), WorkBudget(spent - 1))


def test_fuzzy_work_is_bounded_by_the_cells_within_the_cutoff() -> None:
    resolver = AppResolver(APPS)
    budget = WorkBudget(UTTERANCE_BUDGET)
    resolver.resolve_fuzzy(tokenize("terminl"), budget)
    counting = COUNT_UNITS + len("terminl") // COUNT_CHARS_PER_UNIT
    lengths = {19, 7, 8, 18}  # one unit per length of name
    firefox = BOUND_UNITS + len(set("firefox"))  # f, o, x in surplus: beyond limit 1
    terminal = BOUND_UNITS + len(set("terminal"))
    terminal += CALL_UNITS + 7 * (ROW_UNITS + 2 * 2 + 1) + SCORE_UNITS  # 7 rows within limit 2
    assert UTTERANCE_BUDGET - budget.left <= counting + len(lengths) + firefox + terminal


def test_names_of_the_right_length_but_other_characters_skip_the_edit_distance() -> None:
    resolver = AppResolver(
        (AppEntry(AppId("a"), ("qwxzjvkq",)), AppEntry(AppId("b"), ("zzzzzzzz",)))
    )
    budget = WorkBudget(UTTERANCE_BUDGET)
    assert resolver.resolve_fuzzy(tokenize("terminal"), budget) is AppResolutionFailure.UNKNOWN
    counting = COUNT_UNITS + len("terminal") // COUNT_CHARS_PER_UNIT
    bounds = (BOUND_UNITS + len(set("qwxzjvkq"))) + (BOUND_UNITS + 1)
    assert UTTERANCE_BUDGET - budget.left == counting + 1 + bounds


def test_names_whose_length_rules_them_out_cost_one_unit_per_length() -> None:
    budget = WorkBudget(UTTERANCE_BUDGET)
    phrase = tokenize("x" * (MAX_NAME_CHARS + 1))
    assert AppResolver(APPS).resolve_fuzzy(phrase, budget) is AppResolutionFailure.UNKNOWN
    counting = COUNT_UNITS + (MAX_NAME_CHARS + 1) // COUNT_CHARS_PER_UNIT
    assert UTTERANCE_BUDGET - budget.left == counting + len({19, 7, 8, 18})


def test_similarity_is_exact_at_the_threshold() -> None:
    """Twenty characters with three edits is exactly 0.85: no floating-point rounding decides."""
    resolver = AppResolver((AppEntry(AppId("a"), ("abcdefghijklmnopqrst",)),))
    assert resolve(resolver, "abcdefghijklmnopqxyz") == ResolvedApp(AppId("a"))
    assert resolve(resolver, "abcdefghijklmnopwxyz") is AppResolutionFailure.UNKNOWN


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
    with pytest.raises(ValueError, match=f"at most {MAX_APPS} apps"):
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


def test_an_app_needs_one_to_a_few_names() -> None:
    problem = f"1 to {MAX_NAMES_PER_APP} names"
    with pytest.raises(ValueError, match=problem):
        AppEntry(AppId("a"), ())
    with pytest.raises(ValueError, match=problem):
        AppEntry(AppId("a"), tuple(f"name {i}" for i in range(MAX_NAMES_PER_APP + 1)))


def test_a_single_string_is_not_mistaken_for_several_names() -> None:
    with pytest.raises(TypeError, match="tuple"):
        AppEntry(AppId("a"), "Terminal")


def test_a_phrase_that_is_exactly_an_apps_id_names_that_app() -> None:
    # Parrot ships firefox-selector and the user added firefox, both named "Firefox".
    resolver = AppResolver(
        (
            AppEntry(AppId("firefox"), ("Firefox", "Web Browser")),
            AppEntry(AppId("firefox-selector"), ("Firefox", "Web Browser")),
            AppEntry(AppId("firefox-esr"), ("Firefox ESR", "Web Browser", "firefox")),
        )
    )

    assert resolver.resolve_exact(tokenize("firefox")) == ResolvedApp(AppId("firefox"))
    assert resolver.resolve_exact(tokenize("Firefox")) == ResolvedApp(AppId("firefox"))
    # A shared name that is no app's id stays ambiguous: the resolver never guesses.
    assert resolver.resolve_exact(tokenize("web browser")) is AppResolutionFailure.AMBIGUOUS
