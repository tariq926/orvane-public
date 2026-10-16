"""Semantic turn completeness: whether the user seems finished speaking (blueprint 9.1).

VAD silence alone ends turns too early on trailing words ("and…", "the…") and too late on
clear completions. This module scores the latest partial transcript so the audio process can
ask for a longer silence run when the phrase looks unfinished.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

_WORD = re.compile(r"[A-Za-z0-9']+")

# Function words that usually continue a phrase when they are the last word.
_CONTINUATIONS: Final = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "if",
        "of",
        "to",
        "for",
        "with",
        "on",
        "in",
        "at",
        "by",
        "from",
        "as",
        "than",
        "that",
        "which",
        "who",
        "whom",
        "whose",
        "my",
        "your",
        "our",
        "their",
        "his",
        "her",
        "its",
        "i",
        "we",
        "they",
        "he",
        "she",
        "it",
        "please",
        "um",
        "uh",
        "er",
        "so",
        "because",
        "when",
        "while",
        "after",
        "before",
        "about",
    }
)

_TERMINAL_PUNCT: Final = frozenset(".?!")


class Completeness(StrEnum):
    """Whether the latest words look like a finished utterance."""

    COMPLETE = "complete"
    INCOMPLETE = "incomplete"
    EMPTY = "empty"


@dataclass(frozen=True, slots=True)
class TurnHint:
    """Advice for the endpointer from transcript semantics.

    Attributes:
        completeness: Linguistic read of the latest partial.
        extra_end_frames: Extra non-speech frames to require before ending when incomplete.
    """

    completeness: Completeness
    extra_end_frames: int


def score_transcript(text: str, *, incomplete_extra_frames: int = 10) -> TurnHint:
    """Score `text` for turn completeness.

    Args:
        text: Latest partial or final-looking transcript; may be blank.
        incomplete_extra_frames: Extra silence frames when the last word looks like a hang.

    Returns:
        A hint the endpointer can apply on top of VAD silence.
    """
    stripped = text.strip()
    if not stripped:
        return TurnHint(Completeness.EMPTY, 0)
    if stripped[-1] in _TERMINAL_PUNCT:
        return TurnHint(Completeness.COMPLETE, 0)
    words = _WORD.findall(stripped.lower())
    if not words:
        return TurnHint(Completeness.EMPTY, 0)
    if words[-1] in _CONTINUATIONS:
        return TurnHint(Completeness.INCOMPLETE, incomplete_extra_frames)
    return TurnHint(Completeness.COMPLETE, 0)
