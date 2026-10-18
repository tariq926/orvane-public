"""Matching an utterance against every loaded language pack, deterministically.

An utterance is recognised only when every way it can be read agrees on one intent. Two intents,
two slot readings that mean different things, or an app name that fits several apps all make it
ambiguous, and the reflex layer declines instead of picking one.

Control phrases (stop, cancel) are matched first, exactly, from a table keyed by primitive root:
the shortest phrase whose repetition gives the utterance ("stop" for "stop stop stop"). So a
control phrase and all its repetitions share one meaning, and a pack that would give them
different meanings is refused. Packs are also checked when loaded so no other phrase can match a
control phrase or any repetition of one, which makes the shortcut exact. Everything else is
charged to a `WorkBudget`, so a hostile pack or a huge app list cannot stall the reflex path.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final, final

from orvane.reflex.apps import (
    AppResolution,
    AppResolutionFailure,
    AppResolver,
    AppSource,
    ResolvedApp,
)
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
from orvane.reflex.normalize import MAX_TOKENS, Tokens, normalize
from orvane.reflex.packs import BUILTIN_PACK, GrammarPack, Phrase

MAX_PACKS: Final = 8
"""Most language packs loaded at once, trusted and community together, besides the built-in one."""

PACK_CHECK_BUDGET: Final = 600_000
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

    def __init__(
        self,
        *,
        trusted: Sequence[GrammarPack],
        community: Sequence[GrammarPack] = (),
        apps: AppSource,
    ) -> None:
        """Load the built-in pack, then `trusted` packs, then `community` packs, in that order.

        Each pack is checked against the packs loaded before it, so trusted packs (Orvane's own,
        reviewed) always win conflicts. A community pack that would break the safety net,
        repeats a language, exceeds `MAX_PACKS` or is too complex to check is left out and
        reported in `rejected_packs`; the built-in "stop" and "cancel" always load. App names
        resolve with `apps`, read afresh for each utterance (a fixed `AppResolver` is its own
        source).

        Raises:
            GrammarError: If a trusted pack fails those checks: that is a defect in Orvane.
        """
        accepted: list[GrammarPack] = [BUILTIN_PACK]
        for pack in trusted:
            problem: str | None = None
            try:
                _check_pack(pack, accepted)
            except GrammarError as err:
                problem = str(err)
            if problem is not None:
                raise GrammarError(f"{pack.language}: {problem}")
            accepted.append(pack)
        rejected: list[PackRejection] = []
        for pack in community:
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
            recognition = _Recognition(self._apps.current(), WorkBudget(UTTERANCE_BUDGET))
            return recognition.run(self._phrases, tokens)
        except WorkBudgetExceededError:
            return Unmatched(UnmatchedReason.TOO_COMPLEX)

    def _control(self, tokens: Tokens) -> ReflexMatch | None:
        """The control intent `tokens` say once or repeat; `None` when they are not one."""
        return self._controls.get(_primitive_root(tokens))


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
        """Resolve each app span on its own: by alias or exact name, else by similarity.

        Every span is resolved, so readings that name different apps disagree (`AMBIGUOUS`);
        no reading, and so no pack, can silence another by resolving exactly.
        """
        return {span: self._resolve_app(span) for span in spans}

    def _resolve_app(self, span: Tokens) -> AppResolution:
        exact = self._apps.resolve_exact(span)
        if exact is not AppResolutionFailure.UNKNOWN:
            return exact
        return self._apps.resolve_fuzzy(span, self._budget)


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


def _primitive_root(tokens: Tokens) -> Tokens:
    """The shortest prefix whose repetition is `tokens` (`tokens` itself if none is shorter)."""
    for length in range(1, len(tokens) // 2 + 1):
        repeats, remainder = divmod(len(tokens), length)
        if remainder == 0 and tokens[:length] * repeats == tokens:
            return tokens[:length]
    return tokens


def _control_table(packs: Sequence[GrammarPack]) -> Mapping[Tokens, ReflexMatch]:
    """Map each control phrase's primitive root to its intent and the languages declaring it."""
    kinds: dict[Tokens, IntentKind] = {}
    languages: dict[Tokens, set[str]] = {}
    for pack in packs:
        for control in pack.controls:
            root = _primitive_root(control.words)
            kinds[root] = control.kind
            languages.setdefault(root, set()).add(pack.language)
    return MappingProxyType(
        {
            root: ReflexMatch(build_intent(kind, {}), frozenset(languages[root]))
            for root, kind in kinds.items()
        }
    )


def _check_pack(pack: GrammarPack, accepted: Sequence[GrammarPack]) -> None:
    """Refuse `pack` if loading it after `accepted` would weaken the safety net.

    Raises:
        GrammarError: If there are already `MAX_PACKS` packs, the language is taken, control
            phrases sharing a primitive root would name both control intents, a phrase of `pack`
            would match any control phrase or repetition of one, a control phrase of `pack` (or
            a repetition) would be matched by an accepted phrase, or the check needs more than
            `PACK_CHECK_BUDGET` work.
    """
    if len(accepted) > MAX_PACKS:
        raise GrammarError(f"at most {MAX_PACKS} language packs can be loaded")
    if any(other.language == pack.language for other in accepted):
        raise GrammarError("another pack already has this language")
    known = {
        _primitive_root(control.words): control.kind
        for other in accepted
        for control in other.controls
    }
    for control in pack.controls:
        if known.setdefault(_primitive_root(control.words), control.kind) is not control.kind:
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
    own = {_primitive_root(control.words): control.kind for control in pack.controls}
    for other in accepted:
        for phrase in _ordinary(other.phrases):
            if _matches_any(phrase, own, budget):
                raise GrammarError(
                    f"a control phrase is matched by a {phrase.kind} phrase of {other.language}"
                )


def _ordinary(phrases: Iterable[Phrase]) -> Iterable[Phrase]:
    """Phrases of intents other than the control intents, which are matched from a table."""
    return (phrase for phrase in phrases if phrase.kind not in CONTROL_KINDS)


def _matches_any(phrase: Phrase, roots: Iterable[Tokens], budget: WorkBudget) -> bool:
    """Whether `phrase` matches any control root, said once or repeated within `MAX_TOKENS`."""
    required = phrase.template.required_words
    return any(
        phrase.template.readings(root * repeats, budget)
        for root in roots
        if required <= frozenset(root)
        for repeats in range(1, MAX_TOKENS // len(root) + 1)
    )
