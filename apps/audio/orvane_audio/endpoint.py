"""Endpointing: turning per-frame speech probabilities into turns (ADR 0014).

A turn starts after a run of frames that are confidently speech, and ends after a run of frames
that are confidently not. The gap between the two thresholds is hysteresis: a probability that
wavers around one value neither starts nor ends a turn.

While a reply is playing the speaker's own voice can leak back into the microphone, and without
real echo cancellation it would look like the user talking over the reply. So a barge-in needs
both a higher probability and a longer run (about 300 ms) than an ordinary start. Headphones or
PipeWire's echo canceller remove most of the leak; with the canceller, `ECHO_CANCELLED` still
asks a little more of a barge-in than of a start, for the residue it leaves.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Final, final

from orvane.voice.protocol import MAX_ENDPOINT_US
from orvane.voice.session import MAX_TURN_AUDIO_BYTES
from orvane_audio.errors import AudioConfigError
from orvane_audio.vad import FRAME_BYTES, FRAME_US

_MAX_TURN_FRAMES: Final = MAX_TURN_AUDIO_BYTES // FRAME_BYTES


@dataclass(frozen=True, slots=True)
class EndpointConfig:
    """When speech starts a turn, interrupts a reply, or ends a turn.

    Attributes:
        start_threshold: Probability at or above which a frame counts towards starting a turn.
        end_threshold: Probability below which a frame counts towards ending one.
        start_frames: Consecutive speech frames that start a turn (3 frames is 96 ms).
        end_frames: Consecutive non-speech frames that end a turn (15 frames is 480 ms).
        barge_in_threshold: The start threshold while a reply is playing.
        barge_in_frames: The start run while a reply is playing (9 frames is 288 ms).
        preroll_frames: Frames kept from before the start was declared and sent with the
            turn, so its first syllable is not lost; at least the longer start run.
        max_turn_frames: Frames after which a turn is ended even if the user keeps talking,
            so it stays within what the daemon accepts for one turn.
    """

    start_threshold: float = 0.5
    end_threshold: float = 0.35
    start_frames: int = 3
    end_frames: int = 15
    barge_in_threshold: float = 0.8
    barge_in_frames: int = 9
    preroll_frames: int = 12
    max_turn_frames: int = 937

    def __post_init__(self) -> None:
        """Reject settings that would make turns unreliable or too long for the daemon.

        Raises:
            AudioConfigError: A threshold or count is out of range or out of order.
        """
        if not 0.0 < self.end_threshold <= self.start_threshold <= self.barge_in_threshold < 1.0:
            raise AudioConfigError(
                "endpoint thresholds must satisfy 0 < end <= start <= barge-in < 1"
            )
        if min(self.start_frames, self.end_frames, self.barge_in_frames) < 1:
            raise AudioConfigError("endpoint frame counts must be at least 1")
        if self.barge_in_frames < self.start_frames:
            raise AudioConfigError("a barge-in must need at least as long a run as a start")
        if self.end_frames * FRAME_US > MAX_ENDPOINT_US:
            raise AudioConfigError("the end run is longer than the protocol's endpoint limit")
        if self.preroll_frames < self.barge_in_frames:
            raise AudioConfigError("the pre-roll must cover the longest start run")
        if not self.preroll_frames < self.max_turn_frames <= _MAX_TURN_FRAMES:
            raise AudioConfigError(
                "the turn limit must exceed the pre-roll and fit one daemon turn"
            )


ECHO_CANCELLED: Final = EndpointConfig(barge_in_threshold=0.6, barge_in_frames=5)
"""Settings for an echo-cancelled microphone: a barge-in needs 0.6 for 160 ms, not 0.8 for 288."""

# Open-mic dogfood: wait longer after speech (~800 ms) so trailing syllables land in the
# turn. Start a little more readily than PTT, and keep almost a second of pre-roll so the
# first words are not lost while the VAD is still deciding the turn has begun (dogfood:
# transcripts that began mid-phrase).
_OPEN_MIC_END_FRAMES: Final = 25
_OPEN_MIC_START_THRESHOLD: Final = 0.45
_OPEN_MIC_START_FRAMES: Final = 3
_OPEN_MIC_PREROLL_FRAMES: Final = 30
"""~960 ms at 32 ms/frame — covers a soft onset before the start run."""


def endpoint_config(*, echo_cancelled: bool, open_mic: bool = False) -> EndpointConfig:
    """The settings for a microphone with or without the reply's echo removed.

    Args:
        echo_cancelled: Use the softer barge-in bar when PipeWire/software AEC is active.
        open_mic: Always-on listening; longer end silence and a longer pre-roll than PTT.
    """
    base = ECHO_CANCELLED if echo_cancelled else EndpointConfig()
    if not open_mic:
        return base
    return replace(
        base,
        start_threshold=_OPEN_MIC_START_THRESHOLD,
        start_frames=_OPEN_MIC_START_FRAMES,
        end_frames=_OPEN_MIC_END_FRAMES,
        preroll_frames=max(
            base.preroll_frames,
            base.barge_in_frames,
            _OPEN_MIC_START_FRAMES,
            _OPEN_MIC_PREROLL_FRAMES,
        ),
    )


@dataclass(frozen=True, slots=True)
class TurnStarted:
    """Speech began; the pre-roll and every frame from now on belong to the new turn."""


@dataclass(frozen=True, slots=True)
class TurnEnded:
    """The turn is over; no more of its audio follows.

    Attributes:
        endpoint_us: Microseconds from the last speech frame to this decision.
    """

    endpoint_us: int


EndpointEvent = TurnStarted | TurnEnded


@final
class Endpointer:
    """Follows one stream of frame probabilities and reports turn starts and ends."""

    def __init__(self, config: EndpointConfig) -> None:
        """Start outside any turn."""
        self._config = config
        self._speaking = False
        self._run = 0
        """Consecutive frames counting towards the next transition."""
        self._turn_frames = 0
        self._extra_end_frames = 0
        """Semantic hold: extra silence frames while the partial looks unfinished."""

    @property
    def speaking(self) -> bool:
        """Whether a turn is in progress, so frames should be sent."""
        return self._speaking

    def push(self, probability: float, *, playing: bool) -> EndpointEvent | None:
        """Account for one frame and report a transition it completes, if any.

        Args:
            probability: The frame's speech probability.
            playing: Whether a reply is audible right now, which raises the bar to start.

        Returns:
            `TurnStarted`, `TurnEnded`, or None when nothing changed.

        Raises:
            ValueError: `probability` is not a number from 0 to 1.
        """
        if math.isnan(probability) or not 0.0 <= probability <= 1.0:
            raise ValueError("a speech probability must be from 0 to 1")
        if self._speaking:
            return self._push_in_turn(probability)
        return self._push_outside_turn(probability, playing=playing)

    def reset(self) -> None:
        """Abandon any turn in progress, as after a lost connection."""
        self._speaking = False
        self._run = 0
        self._turn_frames = 0
        self._extra_end_frames = 0

    def set_extra_end_frames(self, frames: int) -> None:
        """Ask for `frames` more silence before ending (semantic turn detector)."""
        self._extra_end_frames = max(0, frames)

    def _push_outside_turn(self, probability: float, *, playing: bool) -> TurnStarted | None:
        config = self._config
        threshold = config.barge_in_threshold if playing else config.start_threshold
        needed = config.barge_in_frames if playing else config.start_frames
        self._run = self._run + 1 if probability >= threshold else 0
        if self._run < needed:
            return None
        self._speaking = True
        self._run = 0
        self._turn_frames = 0
        return TurnStarted()

    def _push_in_turn(self, probability: float) -> TurnEnded | None:
        config = self._config
        self._turn_frames += 1
        self._run = self._run + 1 if probability < config.end_threshold else 0
        needed = config.end_frames + self._extra_end_frames
        if self._run >= needed:
            return self._end(endpoint_us=self._run * FRAME_US)
        if self._turn_frames + config.preroll_frames >= config.max_turn_frames:
            return self._end(endpoint_us=self._run * FRAME_US)
        return None

    def _end(self, *, endpoint_us: int) -> TurnEnded:
        self.reset()
        return TurnEnded(endpoint_us=endpoint_us)
