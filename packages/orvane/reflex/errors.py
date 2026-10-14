"""Failures of the reflex layer. Messages never quote utterances or language-pack text."""

from __future__ import annotations

from orvane.common.errors import OrvaneError


class ReflexError(OrvaneError):
    """Base class for reflex layer failures."""


class GrammarError(ReflexError):
    """A language pack or one of its phrase templates is invalid."""


class UtteranceTooLongError(ReflexError):
    """An utterance is longer than any command the reflex layer recognises."""


class WorkBudgetExceededError(ReflexError):
    """Matching needed more work than its budget allows."""
