"""What the voice session needs from the rest of Orvane, as interfaces.

The session depends only on these protocols, so it is tested with fakes and the real speech
engines and Ledger plug in at the daemon's composition root. Every implementation reports
failure by raising an `OrvaneError` subclass; the session turns that into a failed turn instead
of a dropped connection. Messages must not quote the speech or text they were given.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from orvane.voice.latency import LatencyWaterfall, StageMarker


class SpeechToText(Protocol):
    """Transcribes one turn of microphone audio."""

    async def transcribe(self, pcm: bytes) -> str:
        """Return the transcript of `pcm` (wire format, non-empty); empty if nothing was said."""
        ...


class TextToSpeech(Protocol):
    """Synthesizes one sentence."""

    async def synthesize(self, sentence: str) -> bytes:
        """Return `sentence` spoken, as whole samples in the wire format."""
        ...


class TurnResponder(Protocol):
    """Handles a transcript exactly as typed text: reflex, planner, policy, action, Ledger."""

    def stream(self, transcript: str, marker: StageMarker) -> AsyncIterator[str]:
        """Yield speakable sentences in order, as soon as each is ready.

        Args:
            transcript: The user's words; a non-blank utterance, never an authorization.
            marker: Receives the `ROUTED` and `FIRST_MODEL_TEXT` stages as they happen.

        Yields:
            Non-blank sentences. An empty stream means stay silent. Implementations may
            yield the first sentence while the model is still generating later ones.
        """
        ...


class TurnOutcome(StrEnum):
    """How a turn ended."""

    SPOKEN = "spoken"
    """At least one sentence of the reply was sent to be played."""
    SILENT = "silent"
    """Nothing was said, or the reply was empty."""
    ABANDONED = "abandoned"
    """A barge-in, "stop" or disconnect overtook the turn; anything it did is still recorded."""
    FAILED = "failed"
    """Transcription, the responder or synthesis raised an `OrvaneError`."""


@dataclass(frozen=True, slots=True)
class TurnRecord:
    """The latency record kept for every turn that reached the end of speech.

    Attributes:
        turn: The turn number the audio process assigned.
        outcome: How the turn ended.
        waterfall: The stages it reached and how long each took.
    """

    turn: int
    outcome: TurnOutcome
    waterfall: LatencyWaterfall


class TurnRecorder(Protocol):
    """Keeps each turn's latency record (in the Ledger, once wired)."""

    async def record(self, record: TurnRecord) -> None:
        """Store `record`; it holds timings only, never speech or text."""
        ...
