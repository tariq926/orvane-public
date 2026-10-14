"""Matching an utterance against every loaded language pack, deterministically.

An utterance is recognised only when every way it can be read agrees on one intent. Two intents,
two slot readings that mean different things, or an app name that fits several apps all make it
ambiguous, and the reflex layer declines instead of picking one.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, final

from orvane.reflex.apps import AppResolutionFailure, AppResolver, ResolvedApp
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
from orvane.reflex.errors import GrammarError, UtteranceTooLongError
from orvane.reflex.grammar import Reading
from orvane.reflex.normalize import Tokens, normalize
from orvane.reflex.packs import BUILTIN_PACK, GrammarPack, Phrase

MAX_PACKS: Final = 8
"""Most language packs loaded at once, besides the built-in one; bounds matching work."""

_MAX_PERCENT_DIGITS: Final = 3


class UnmatchedReason(StrEnum):
    """Why the reflex layer declined an utterance."""

    NO_MATCH = "no_match"
    AMBIGUOUS = "ambiguous"
    TOO_LONG = "too_long"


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
class _LoadedPhrase:
    language: str
    phrase: Phrase


@final
class Reflex:
    """Deterministic recognition over the built-in control phrases and the given packs."""

    def __init__(self, packs: Sequence[GrammarPack], apps: AppResolver) -> None:
        """Load `packs` alongside the built-in pack, resolving app names with `apps`.

        Raises:
            GrammarError: If there are too many packs, two share a language, one control phrase
                names two control intents, or any other phrase also matches a control phrase.
        """
        if len(packs) > MAX_PACKS:
            raise GrammarError(f"at most {MAX_PACKS} language packs can be loaded")
        loaded = (BUILTIN_PACK, *packs)
        languages = [pack.language for pack in loaded]
        if len(set(languages)) != len(languages):
            raise GrammarError("two language packs share a language")
        _check_controls(loaded)
        self._phrases = tuple(
            _LoadedPhrase(pack.language, phrase) for pack in loaded for phrase in pack.phrases
        )
        self._apps = apps

    def match(self, utterance: str) -> ReflexMatch | Unmatched:
        """Return the one intent `utterance` means, or why the reflex layer declines it."""
        try:
            tokens = normalize(utterance)
        except UtteranceTooLongError:
            return Unmatched(UnmatchedReason.TOO_LONG)
        return _Recognition(self._apps).run(self._phrases, tokens)


class _Rejected(StrEnum):
    """Why a reading is not an intent."""

    UNFIT = "unfit"
    """A slot cannot hold its words (`101`, an unknown app): this reading is not the intent."""

    AMBIGUOUS = "ambiguous"
    """A slot's words fit several values (an app name close to two apps)."""


class _Recognition:
    """One utterance's matching, with app resolution cached across readings."""

    def __init__(self, apps: AppResolver) -> None:
        self._apps = apps
        self._resolved: dict[Tokens, AppId | _Rejected] = {}

    def run(self, phrases: Sequence[_LoadedPhrase], tokens: Tokens) -> ReflexMatch | Unmatched:
        if not tokens:
            return Unmatched(UnmatchedReason.NO_MATCH)
        found: dict[Intent, set[str]] = {}
        ambiguous = False
        for loaded in phrases:
            for reading in loaded.phrase.template.readings(tokens):
                outcome = self._interpret(loaded.phrase.kind, reading)
                if outcome is _Rejected.AMBIGUOUS:
                    ambiguous = True
                elif not isinstance(outcome, _Rejected):
                    found.setdefault(outcome, set()).add(loaded.language)
        if ambiguous or len(found) > 1:
            return Unmatched(UnmatchedReason.AMBIGUOUS)
        if not found:
            return Unmatched(UnmatchedReason.NO_MATCH)
        ((intent, languages),) = found.items()
        return ReflexMatch(intent, frozenset(languages))

    def _interpret(self, kind: IntentKind, reading: Reading) -> Intent | _Rejected:
        signature = SIGNATURES[kind]
        values: dict[str, SlotValue] = {}
        for name, words in reading:
            value = self._slot_value(signature[name], words)
            if isinstance(value, _Rejected):
                return value
            values[name] = value
        return build_intent(kind, values)

    def _slot_value(self, slot_type: SlotType, words: Tokens) -> SlotValue | _Rejected:
        match slot_type:
            case SlotType.PERCENT:
                return _percent(words)
            case SlotType.APP:
                resolved = self._resolved.get(words)
                if resolved is None:
                    resolved = _app(self._apps.resolve(words))
                    self._resolved[words] = resolved
                return resolved


def _percent(words: Tokens) -> Percent | _Rejected:
    """Read `50` or `50%` as a percentage; anything else, including `101`, is unfit."""
    (word,) = words
    digits = word.removesuffix("%")
    if not (1 <= len(digits) <= _MAX_PERCENT_DIGITS and digits.isdecimal()):
        return _Rejected.UNFIT
    value = int(digits)
    return Percent(value) if value <= MAX_PERCENT else _Rejected.UNFIT


def _app(resolution: ResolvedApp | AppResolutionFailure) -> AppId | _Rejected:
    match resolution:
        case ResolvedApp(app_id=app_id):
            return app_id
        case AppResolutionFailure.AMBIGUOUS:
            return _Rejected.AMBIGUOUS
        case AppResolutionFailure.UNKNOWN:
            return _Rejected.UNFIT


def _check_controls(packs: Sequence[GrammarPack]) -> None:
    """Keep the safety net exact: each control phrase means one control intent and nothing else.

    Control phrases are plain words, so each is checked against every other template exactly.
    """
    controls: dict[Tokens, IntentKind] = {}
    for pack in packs:
        for control in pack.controls:
            if controls.setdefault(control.words, control.kind) != control.kind:
                raise GrammarError(f"{pack.language}: a phrase names two control intents")
    for pack in packs:
        for phrase in pack.phrases:
            if phrase.kind in CONTROL_KINDS:
                continue
            if any(phrase.template.readings(words) for words in controls):
                raise GrammarError(
                    f"{pack.language}: a {phrase.kind} phrase matches a control phrase"
                )
