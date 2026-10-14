"""Resolving a spoken or typed app name to exactly one installed app, or to nothing.

The resolver never guesses. `resolve_exact` tries learned aliases ("my editor"), then exact names;
`resolve_fuzzy` scores name similarity, which must clear a threshold and lead the best other app by
a margin. Anything else is unknown or ambiguous, and the utterance falls through to cognition,
which can ask.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import StrEnum
from types import MappingProxyType
from typing import Final, TypeAlias, final

from orvane.reflex.budget import WorkBudget
from orvane.reflex.catalog import AppId
from orvane.reflex.normalize import Tokens, tokenize

MAX_APPS: Final = 1024
"""Most apps one resolver holds, which bounds fuzzy matching work."""

MAX_ALIASES: Final = 512
"""Most learned aliases one resolver holds."""

MAX_NAMES_PER_APP: Final = 4
"""Most names one app may be known by (its display name, short name, generic name...)."""

MAX_NAME_CHARS: Final = 128
"""Longest app name or alias."""

MAX_NAME_WORDS: Final = 8
"""Most words an app name or alias may normalise to."""

FUZZY_THRESHOLD: Final = 0.85
"""Least similarity (difflib ratio) for a fuzzy match."""

FUZZY_LEAD: Final = 0.1
"""Least margin by which a fuzzy match must beat the best other app."""

_QUICK_UNITS_PER_CHAR: Final = 4
"""Characters per budget unit for difflib's `quick_ratio`, which counts characters (measured at
about 0.15 microseconds per character against 0.8 per unit)."""

_RATIO_CELLS_PER_UNIT: Final = 32
"""difflib's exact `ratio` costs about `a + b + a * b / 32` units for texts of `a` and `b`
characters (measured up to 128 characters, where it is about 1.8 microseconds per character)."""


@dataclass(frozen=True, slots=True)
class AppEntry:
    """An installed app, as the platform layer lists it, with every name it is known by."""

    app_id: AppId
    names: tuple[str, ...]

    def __post_init__(self) -> None:
        """Refuse an app with no names, too many, or names that cannot be matched."""
        if not isinstance(self.names, tuple):
            raise TypeError("app names must be a tuple of names")
        if not 1 <= len(self.names) <= MAX_NAMES_PER_APP:
            raise ValueError(f"apps must have 1 to {MAX_NAMES_PER_APP} names")
        for name in self.names:
            _words(name, "app names")


@dataclass(frozen=True, slots=True)
class ResolvedApp:
    """The phrase names exactly this app."""

    app_id: AppId


class AppResolutionFailure(StrEnum):
    """Why a phrase names no single app."""

    UNKNOWN = "unknown"
    AMBIGUOUS = "ambiguous"


AppResolution: TypeAlias = ResolvedApp | AppResolutionFailure


@dataclass(frozen=True, slots=True)
class _Name:
    app_id: AppId
    words: Tokens
    text: str


@final
class AppResolver:
    """An immutable snapshot of installed apps and learned aliases.

    The platform layer builds a new resolver when the installed apps or aliases change.
    """

    def __init__(
        self,
        apps: Sequence[AppEntry] = (),
        aliases: Mapping[str, AppId] = MappingProxyType({}),
    ) -> None:
        """Index `apps` and `aliases` (phrase to app id) by their normalised words.

        An alias may name an app that is not installed; it then resolves as unknown.

        Raises:
            ValueError: If there are too many apps or aliases, two apps share an id, an alias is
                not a usable name, or two aliases with the same words name different apps.
        """
        if len(apps) > MAX_APPS:
            raise ValueError(f"a resolver holds at most {MAX_APPS} apps")
        if len(aliases) > MAX_ALIASES:
            raise ValueError(f"a resolver holds at most {MAX_ALIASES} aliases")
        if len({app.app_id for app in apps}) != len(apps):
            raise ValueError("app ids must be unique")
        self._installed = frozenset(app.app_id for app in apps)
        self._names = tuple(
            _Name(app.app_id, words, " ".join(words)) for app in apps for words in _names(app)
        )
        self._aliases = _index_aliases(aliases)
        exact: dict[Tokens, list[_Name]] = {}
        for name in self._names:
            exact.setdefault(name.words, []).append(name)
        self._exact: Mapping[Tokens, tuple[_Name, ...]] = MappingProxyType(
            {words: tuple(names) for words, names in exact.items()}
        )

    def resolve_exact(self, phrase: Tokens) -> AppResolution:
        """Return the app `phrase` names by alias or exact name, or why there is none.

        An alias whose app is not installed is unknown, even if an installed app has that name:
        the alias records which app the user means, and opening another would be a guess.
        """
        alias = self._aliases.get(phrase)
        if alias is not None:
            return ResolvedApp(alias) if alias in self._installed else AppResolutionFailure.UNKNOWN
        exact = {name.app_id for name in self._exact.get(phrase, ())}
        if not exact:
            return AppResolutionFailure.UNKNOWN
        return _single(exact)

    def resolve_fuzzy(self, phrase: Tokens, budget: WorkBudget) -> AppResolution:
        """Return the one app whose name is clearly most similar to `phrase`, or why there is none.

        Scores like `difflib.get_close_matches`, cheap upper bounds first: names scoring below
        `FUZZY_THRESHOLD - FUZZY_LEAD` can neither match nor make a match ambiguous, so their
        exact ratio is never computed. Each step spends `budget` in proportion to its measured
        cost, so work is bounded at any name length. A phrase longer than any name allowed is
        unknown without comparison.

        Raises:
            WorkBudgetExceededError: If `budget` runs out.
        """
        text = " ".join(phrase)
        if len(text) > MAX_NAME_CHARS:
            return AppResolutionFailure.UNKNOWN
        relevant = FUZZY_THRESHOLD - FUZZY_LEAD
        matcher = SequenceMatcher(autojunk=False)
        matcher.set_seq2(text)
        best: dict[AppId, float] = {}
        for name in self._names:
            budget.spend()
            matcher.set_seq1(name.text)
            if matcher.real_quick_ratio() < relevant:
                continue
            budget.spend((len(name.text) + len(text)) // _QUICK_UNITS_PER_CHAR)
            if matcher.quick_ratio() < relevant:
                continue
            budget.spend(_ratio_cost(len(name.text), len(text)))
            score = matcher.ratio()
            if score >= relevant:
                best[name.app_id] = max(score, best.get(name.app_id, 0.0))
        ranked = sorted(best.values(), reverse=True)
        if not ranked or ranked[0] < FUZZY_THRESHOLD:
            return AppResolutionFailure.UNKNOWN
        if len(ranked) > 1 and ranked[0] - ranked[1] < FUZZY_LEAD:
            return AppResolutionFailure.AMBIGUOUS
        return ResolvedApp(max(best, key=best.__getitem__))


def _ratio_cost(first: int, second: int) -> int:
    return first + second + first * second // _RATIO_CELLS_PER_UNIT


def _names(app: AppEntry) -> frozenset[Tokens]:
    return frozenset(tokenize(name) for name in app.names)


def _single(app_ids: set[AppId]) -> AppResolution:
    if len(app_ids) > 1:
        return AppResolutionFailure.AMBIGUOUS
    (app_id,) = app_ids
    return ResolvedApp(app_id)


def _index_aliases(aliases: Mapping[str, AppId]) -> Mapping[Tokens, AppId]:
    index: dict[Tokens, AppId] = {}
    for phrase, app_id in aliases.items():
        words = _words(phrase, "aliases")
        if index.setdefault(words, app_id) != app_id:
            raise ValueError("two aliases with the same words name different apps")
    return MappingProxyType(index)


def _words(name: str, what: str) -> Tokens:
    """Return the words of `name`, refusing names that are too long or have no words."""
    if len(name) > MAX_NAME_CHARS:
        raise ValueError(f"{what} may have at most {MAX_NAME_CHARS} characters")
    words = tokenize(name)
    if not 1 <= len(words) <= MAX_NAME_WORDS:
        raise ValueError(f"{what} must have 1 to {MAX_NAME_WORDS} words")
    return words
