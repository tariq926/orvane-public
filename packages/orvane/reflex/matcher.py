"""Matching an utterance against every loaded language pack, deterministically.

An utterance is recognised only when every way it can be read agrees on one intent. Two intents,
two slot readings that mean different things, or an app name that fits several apps all make it
ambiguous, and the reflex layer declines instead of picking one.

Control phrases (stop, cancel) are matched first, exactly, from a table: an utterance that is a
control phrase, or the same control phrase repeated ("stop stop"), is that control intent. Packs
are checked when loaded so no other phrase can match a control phrase, which makes the shortcut
exact. Everything else is charged to a `WorkBudget`, so a hostile pack or a huge app list cannot
stall the reflex path.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final, final

from orvane.reflex.apps import AppResolution, AppResolutionFailure, AppResolver, ResolvedApp
from orvane.reflex.budget import UTTERANCE_BUDGET, WorkBudget
from orvane.reflex.catalog import (
    CONTROL_KINDS,
    MAX_PERCENT,
    SIGNATURES,
    AppId,
    Intent,
    IntentKind,
    Percent,
    SlotType,
    SlotValue,
    build_intent,
)
from orvane.reflex.errors import GrammarError, UtteranceTooLongError, WorkBudgetExceededError
from orvane.reflex.grammar import Reading
from orvane.reflex.normalize import Tokens, normalize
from orvane.reflex.packs import BUILTIN_PACK, GrammarPack, Phrase

MAX_PACKS: Final = 8
"""Most language packs loaded at once, besides the built-in one."""

PACK_CHECK_BUDGET: Final = 200_000
"""Work units the control-phrase conflict check may spend on one pack."""

_MAX_PERCENT_DIGITS: Final = 3


class UnmatchedReason(StrEnum):
    """Why the reflex layer declined an utterance."""

    NO_MATCH = "no_match"
    AMBIGUOUS = "ambiguous"
    TOO_LONG = "too_long"
    TOO_COMPLEX = "too_complex"
    """Matching needed more work than the utterance budget allows."""


@dataclass(frozen=True, slots=True)
class ReflexMatch:
    """The utterance means exactly `intent`, in the pack languages whose phrases matched."""

    intent: Intent
    languages: frozenset[str]


@dataclass(frozen=True, slots=True)
class Unmatched:
    """The reflex layer declines the utterance; it falls through to cognition."""

    reason: UnmatchedReason


@dataclass(frozen=True, slots=True)
class PackRejection:
    """A pack that was not loaded, and why. The message never quotes pack text."""

    language: str
    problem: str


@dataclass(frozen=True, slots=True)
class _LoadedPhrase:
    language: str
    phrase: Phrase
    required: frozenset[str]


@final
class Reflex:
    """Deterministic recognition over the built-in control phrases and the given packs."""

    def __init__(self, packs: Sequence[GrammarPack], apps: AppResolver) -> None:
        """Load `packs` in order alongside the built-in pack, resolving app names with `apps`.

        Each pack is checked against the built-in pack and the packs accepted before it; a pack
        that would break the safety net, repeats a language, exceeds `MAX_PACKS` or is too
        complex to check is left out and reported in `rejected_packs`. The built-in "stop" and
        "cancel" therefore always load, and list trusted packs first so they win conflicts.
        """
        accepted: list[GrammarPack] = [BUILTIN_PACK]
        rejected: list[PackRejection] = []
        for pack in packs:
            try:
                _check_pack(pack, accepted)
            except GrammarError as err:
                rejected.append(PackRejection(pack.language, str(err)))
            else:
                accepted.append(pack)
        self._rejected = tuple(rejected)
        self._controls = _control_table(accepted)
        self._phrases = tuple(
            _LoadedPhrase(pack.language, phrase, phrase.template.required_words)
            for pack in accepted
            for phrase in _ordinary(pack.phrases)
        )
        self._apps = apps

    @property
    def rejected_packs(self) -> tuple[PackRejection, ...]:
        """Packs left out when loading, in the order given."""
        return self._rejected

    def match(self, utterance: str) -> ReflexMatch | Unmatched:
        """Return the one intent `utterance` means, or why the reflex layer declines it."""
        try:
            tokens = normalize(utterance)
        except UtteranceTooLongError:
            return Unmatched(UnmatchedReason.TOO_LONG)
        if not tokens:
            return Unmatched(UnmatchedReason.NO_MATCH)
        control = self._control(tokens)
        if control is not None:
            return control
        try:
            return _Recognition(self._apps, WorkBudget(UTTERANCE_BUDGET)).run(self._phrases, tokens)
        except WorkBudgetExceededError:
            return Unmatched(UnmatchedReason.TOO_COMPLEX)

    def _control(self, tokens: Tokens) -> ReflexMatch | None:
        """The control intent `tokens` say once or repeat; `None` when they are not one."""
        exact = self._controls.get(tokens)
        if exact is not None:
            return exact
        for words, control in self._controls.items():
            repeats, remainder = divmod(len(tokens), len(words))
            if remainder == 0 and tokens == words * repeats:
                return control
        return None


class _Rejected(StrEnum):
    """Why a reading is not an intent."""

    UNFIT = "unfit"
    """A slot cannot hold its words (`101`, an unknown app): this reading is not the intent."""

    AMBIGUOUS = "ambiguous"
    """A slot's words fit several values (an app name close to two apps)."""


@dataclass(frozen=True, slots=True)
class _Candidate:
    language: str
    kind: IntentKind
    reading: Reading


class _Recognition:
    """One utterance's matching under one work budget."""

    def __init__(self, apps: AppResolver, budget: WorkBudget) -> None:
        self._apps = apps
        self._budget = budget

    def run(self, phrases: Sequence[_LoadedPhrase], tokens: Tokens) -> ReflexMatch | Unmatched:
        present = frozenset(tokens)
        candidates = [
            _Candidate(loaded.language, loaded.phrase.kind, reading)
            for loaded in phrases
            if loaded.required <= present
            for reading in loaded.phrase.template.readings(tokens, self._budget)
        ]
        apps = self._resolve_apps(_app_spans(candidates))
        found: dict[Intent, set[str]] = {}
        ambiguous = False
        for candidate in candidates:
            outcome = _interpret(candidate, apps)
            if outcome is _Rejected.AMBIGUOUS:
                ambiguous = True
            elif not isinstance(outcome, _Rejected):
                found.setdefault(outcome, set()).add(candidate.language)
        if ambiguous or len(found) > 1:
            return Unmatched(UnmatchedReason.AMBIGUOUS)
        if not found:
            return Unmatched(UnmatchedReason.NO_MATCH)
        ((intent, languages),) = found.items()
        return ReflexMatch(intent, frozenset(languages))

    def _resolve_apps(self, spans: Sequence[Tokens]) -> Mapping[Tokens, AppResolution]:
        """Resolve every app span, by exact evidence if any span has it, else by similarity.

        When any span names an app by alias or exact name, fuzzy similarity is not consulted for
        the others: exact evidence outranks resemblance, and this keeps work low.
        """
        exact = {span: self._apps.resolve_exact(span) for span in spans}
        if any(result is not AppResolutionFailure.UNKNOWN for result in exact.values()):
            return exact
        return {span: self._apps.resolve_fuzzy(span, self._budget) for span in spans}


def _app_spans(candidates: Iterable[_Candidate]) -> Sequence[Tokens]:
    """Distinct words captured by app slots, sorted so budget use is the same on every run."""
    spans = {
        words
        for candidate in candidates
        for name, words in candidate.reading
        if SIGNATURES[candidate.kind][name] is SlotType.APP
    }
    return sorted(spans)


def _interpret(candidate: _Candidate, apps: Mapping[Tokens, AppResolution]) -> Intent | _Rejected:
    signature = SIGNATURES[candidate.kind]
    values: dict[str, SlotValue] = {}
    for name, words in candidate.reading:
        value: SlotValue | _Rejected
        match signature[name]:
            case SlotType.PERCENT:
                value = _percent(words)
            case SlotType.APP:
                value = _app(apps[words])
        if isinstance(value, _Rejected):
            return value
        values[name] = value
    return build_intent(candidate.kind, values)


def _percent(words: Tokens) -> Percent | _Rejected:
    """Read `50` or `50%`, in the digits of any one script, as a percentage; else unfit."""
    (word,) = words
    digits = word.removesuffix("%")
    if not (1 <= len(digits) <= _MAX_PERCENT_DIGITS and digits.isdecimal()):
        return _Rejected.UNFIT
    if len({ord(digit) - unicodedata.digit(digit) for digit in digits}) != 1:
        return _Rejected.UNFIT
    value = int(digits)
    return Percent(value) if value <= MAX_PERCENT else _Rejected.UNFIT


def _app(resolution: AppResolution) -> AppId | _Rejected:
    match resolution:
        case ResolvedApp(app_id=app_id):
            return app_id
        case AppResolutionFailure.AMBIGUOUS:
            return _Rejected.AMBIGUOUS
        case AppResolutionFailure.UNKNOWN:
            return _Rejected.UNFIT


def _control_table(packs: Sequence[GrammarPack]) -> Mapping[Tokens, ReflexMatch]:
    """Map each control phrase to its intent and the languages that declare it."""
    kinds: dict[Tokens, IntentKind] = {}
    languages: dict[Tokens, set[str]] = {}
    for pack in packs:
        for control in pack.controls:
            kinds[control.words] = control.kind
            languages.setdefault(control.words, set()).add(pack.language)
    return MappingProxyType(
        {
            words: ReflexMatch(build_intent(kind, {}), frozenset(languages[words]))
            for words, kind in kinds.items()
        }
    )


def _check_pack(pack: GrammarPack, accepted: Sequence[GrammarPack]) -> None:
    """Refuse `pack` if loading it after `accepted` would weaken the safety net.

    Raises:
        GrammarError: If there are already `MAX_PACKS` packs, the language is taken, one control
            phrase would name two control intents, a phrase of `pack` would match any control
            phrase, a control phrase of `pack` would be matched by an accepted phrase, or the
            check needs more than `PACK_CHECK_BUDGET` work.
    """
    if len(accepted) > MAX_PACKS:
        raise GrammarError(f"at most {MAX_PACKS} language packs can be loaded")
    if any(other.language == pack.language for other in accepted):
        raise GrammarError("another pack already has this language")
    known = {control.words: control.kind for other in accepted for control in other.controls}
    for control in pack.controls:
        if known.setdefault(control.words, control.kind) is not control.kind:
            raise GrammarError("a phrase names two control intents")
    budget = WorkBudget(PACK_CHECK_BUDGET)
    try:
        _check_shadowing(pack, accepted, known, budget)
    except WorkBudgetExceededError:
        exhausted = True
    else:
        exhausted = False
    if exhausted:
        raise GrammarError("the pack is too complex to check against the control phrases")


def _check_shadowing(
    pack: GrammarPack,
    accepted: Sequence[GrammarPack],
    controls: Mapping[Tokens, IntentKind],
    budget: WorkBudget,
) -> None:
    for phrase in _ordinary(pack.phrases):
        if _matches_any(phrase, controls, budget):
            raise GrammarError(f"a {phrase.kind} phrase matches a control phrase")
    own = {control.words: control.kind for control in pack.controls}
    for other in accepted:
        for phrase in _ordinary(other.phrases):
            if _matches_any(phrase, own, budget):
                raise GrammarError(
                    f"a control phrase is matched by a {phrase.kind} phrase of {other.language}"
                )


def _ordinary(phrases: Iterable[Phrase]) -> Iterable[Phrase]:
    """Phrases of intents other than the control intents, which are matched from a table."""
    return (phrase for phrase in phrases if phrase.kind not in CONTROL_KINDS)


def _matches_any(phrase: Phrase, controls: Iterable[Tokens], budget: WorkBudget) -> bool:
    required = phrase.template.required_words
    return any(
        required <= frozenset(words) and phrase.template.readings(words, budget)
        for words in controls
    )
