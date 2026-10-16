"""Semantic turn completeness scoring."""

from __future__ import annotations

from orvane.voice.turn_detector import Completeness, score_transcript


def test_empty_is_empty() -> None:
    assert score_transcript("").completeness is Completeness.EMPTY
    assert score_transcript("   ").extra_end_frames == 0


def test_terminal_punctuation_is_complete() -> None:
    hint = score_transcript("turn the volume down.")
    assert hint.completeness is Completeness.COMPLETE
    assert hint.extra_end_frames == 0


def test_trailing_continuation_is_incomplete() -> None:
    hint = score_transcript("turn the volume down and")
    assert hint.completeness is Completeness.INCOMPLETE
    assert hint.extra_end_frames == 10


def test_ordinary_phrase_is_complete() -> None:
    assert score_transcript("open firefox").completeness is Completeness.COMPLETE
