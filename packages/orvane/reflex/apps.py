"""Resolving a spoken or typed app name to exactly one installed app, or to nothing.

The resolver never guesses. `resolve_exact` tries learned aliases ("my editor"), then exact names;
`resolve_fuzzy` scores name similarity, which must clear a threshold and lead the best other app by
a margin. Anything else is unknown or ambiguous, and the utterance falls through to cognition,
which can ask.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from types import MappingProxyType
from typing import Final, TypeAlias, final

from orvane.reflex.budget import WorkBudget
from orvane.reflex.catalog import AppId
from orvane.reflex.normalize import Tokens, tokenize
from orvane.reflex.similarity import (
    CharacterCounts,
    bounded_edit_distance,
    edit_distance_lower_bound,
)

MAX_APPS: Final = 256
"""Most apps one resolver holds; with `MAX_NAMES_PER_APP`, sized so an utterance can fuzzily
resolve all its app spans within its work budget. Desktops typically list 100 to 300 apps; with
more, the platform layer passes the most relevant (for example, the most recently used)."""

MAX_ALIASES: Final = 512
"""Most learned aliases one resolver holds."""

MAX_NAMES_PER_APP: Final = 2
"""Most names one app may be known by: its display name and a short name."""

MAX_NAME_CHARS: Final = 128
"""Longest app name or alias."""

MAX_NAME_WORDS: Final = 8
"""Most words an app name or alias may normalise to."""

FUZZY_THRESHOLD: Final = Fraction(85, 100)
"""Least similarity (`1 - edit distance / longer length`) for a fuzzy match."""

FUZZY_LEAD: Final = Fraction(1, 10)
"""Least margin by which a fuzzy match must beat the best other app."""

_CUTOFF: Final = 1 - (FUZZY_THRESHOLD - FUZZY_LEAD)
"""Largest fraction of the longer text an edit distance may be and still matter: a name scoring
below `FUZZY_THRESHOLD - FUZZY_LEAD` can neither match nor make a match ambiguous."""

SCORE_UNITS: Final = 16
"""Units charged per name within the cutoff, for its exact score and the final decision."""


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
    characters: CharacterCounts

    @classmethod
    def of(cls, app_id: AppId, words: Tokens) -> _Name:
        text = " ".join(words)
        return cls(app_id, words, text, CharacterCounts.of(text))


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
        self._names = tuple(_Name.of(app.app_id, words) for app in apps for words in _names(app))
        self._aliases = _index_aliases(aliases)
        exact: dict[Tokens, list[_Name]] = {}
        for name in self._names:
            exact.setdefault(name.words, []).append(name)
        self._exact: Mapping[Tokens, tuple[_Name, ...]] = MappingProxyType(
            {words: tuple(names) for words, names in exact.items()}
        )
        by_length: dict[int, list[_Name]] = {}
        for name in self._names:
            by_length.setdefault(len(name.text), []).append(name)
        self._by_length = tuple(
            (length, tuple(names)) for length, names in sorted(by_length.items())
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

        Similarity is `1 - distance / longer length`, with Levenshtein distance. Names that cannot
        reach `FUZZY_THRESHOLD - FUZZY_LEAD` can neither match nor make a match ambiguous, so
        whole length buckets are skipped (one unit each), names whose character counts already
        differ by more than the cutoff are skipped, and each remaining distance is computed only up
        to that cutoff.

        Raises:
            WorkBudgetExceededError: If `budget` runs out.
        """
        text = " ".join(phrase)
        characters = CharacterCounts.of(text, budget)
        best: dict[AppId, Fraction] = {}
        for length, names in self._by_length:
            budget.spend()
            longest = max(len(text), length)
            limit = longest * _CUTOFF.numerator // _CUTOFF.denominator
            if abs(len(text) - length) > limit:
                continue
            for name in names:
                if edit_distance_lower_bound(name.characters, characters, budget) > limit:
                    continue
                distance = bounded_edit_distance(text, name.text, limit, budget)
                if distance <= limit:
                    budget.spend(SCORE_UNITS)
                    score = 1 - Fraction(distance, longest)
                    if name.app_id not in best or score > best[name.app_id]:
                        best[name.app_id] = score
        return _decide(best)


def _decide(scores: Mapping[AppId, Fraction]) -> AppResolution:
    """Resolve to the best-scoring app if it clears the threshold and leads by the margin.

    One pass, so its work is covered by `SCORE_UNITS` charged per score.
    """
    winner: AppId | None = None
    top = runner_up = Fraction(0)
    for app_id, score in scores.items():
        if winner is None or score > top:
            winner, top, runner_up = app_id, score, top
        elif score > runner_up:
            runner_up = score
    if winner is None or top < FUZZY_THRESHOLD:
        return AppResolutionFailure.UNKNOWN
    if len(scores) > 1 and top - runner_up < FUZZY_LEAD:
        return AppResolutionFailure.AMBIGUOUS
    return ResolvedApp(winner)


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
