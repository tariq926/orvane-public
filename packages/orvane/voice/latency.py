"""Per-turn latency waterfall (blueprint section 9.1).

Every voice turn records when each stage finished, measured from the moment the user stopped
speaking, so a slow turn shows exactly which stage spent the budget. The first stage, endpoint
detection, is measured by the audio process; the rest are marked here in pipeline order. Any
later stage may be skipped (a reflex turn never calls a model), but none may be marked twice or
after a later one, because that would mean the pipeline is miswired.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Protocol

from orvane.common.clock import MonotonicClock
from orvane.voice.errors import LatencyMarkError

TARGET_TOTAL_US: Final = 800_000
"""End of speech to first audio out, the section 9.1 budget."""

_NS_PER_US: Final = 1_000


class Stage(StrEnum):
    """Pipeline stages, declared in the order a turn passes through them."""

    TURN_ENDED = "turn_ended"
    """Endpoint detection declared the turn over (measured by the audio process)."""
    TRANSCRIBED = "transcribed"
    ROUTED = "routed"
    """The reflex layer matched, or the turn was handed to a model."""
    FIRST_MODEL_TEXT = "first_model_text"
    FIRST_AUDIO = "first_audio"
    """The first chunk of spoken reply left for the audio process."""


_ORDER: Final = {stage: index for index, stage in enumerate(Stage)}


class StageMarker(Protocol):
    """Lets the code handling a turn mark the stages only it can see."""

    def mark(self, stage: Stage) -> None:
        """Record that `stage` has just finished."""
        ...


@dataclass(frozen=True, slots=True)
class StageTiming:
    """One bar of the waterfall.

    Attributes:
        stage: The stage that finished.
        elapsed_us: Microseconds since the previous mark (or since the user stopped speaking).
    """

    stage: Stage
    elapsed_us: int


@dataclass(frozen=True, slots=True)
class LatencyWaterfall:
    """The finished stages of one turn, in pipeline order."""

    steps: tuple[StageTiming, ...]

    @property
    def total_us(self) -> int:
        """Microseconds from the user stopping speaking to the last marked stage."""
        return sum(step.elapsed_us for step in self.steps)

    @property
    def over_budget(self) -> bool:
        """Whether the turn took longer than the section 9.1 target."""
        return self.total_us > TARGET_TOTAL_US


class TurnTimer:
    """Records stage marks for one turn; create it when the end of the turn is declared."""

    def __init__(self, clock: MonotonicClock, *, endpoint_us: int) -> None:
        """Start timing the rest of a turn now.

        Args:
            clock: The monotonic clock to read; injected so tests control time.
            endpoint_us: How long endpoint detection took, from the user's last speech to
                declaring the turn over. The audio process measures it, so it becomes the
                `TURN_ENDED` stage without reading this process's clock.

        Raises:
            LatencyMarkError: `endpoint_us` is negative.
        """
        if endpoint_us < 0:
            raise LatencyMarkError("endpoint time cannot be negative")
        self._clock = clock
        self._last_ns = clock.monotonic_ns()
        self._steps: list[StageTiming] = [StageTiming(Stage.TURN_ENDED, endpoint_us)]

    def mark(self, stage: Stage) -> None:
        """Record that `stage` has just finished.

        Args:
            stage: The stage that finished.

        Raises:
            LatencyMarkError: `stage` was already marked, comes before a stage already marked,
                or the clock reads earlier than the previous mark. Nothing is recorded.
        """
        if _ORDER[stage] <= _ORDER[self._steps[-1].stage]:
            raise LatencyMarkError("latency stage marked twice or out of order")
        now_ns = self._clock.monotonic_ns()
        if now_ns < self._last_ns:
            raise LatencyMarkError("monotonic clock ran backwards")
        self._steps.append(
            StageTiming(stage=stage, elapsed_us=(now_ns - self._last_ns) // _NS_PER_US)
        )
        self._last_ns = now_ns

    def waterfall(self) -> LatencyWaterfall:
        """Return the stages marked so far."""
        return LatencyWaterfall(steps=tuple(self._steps))
