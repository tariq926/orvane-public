"""Drive the portrait's mouth from reply PCM as it is queued for playback.

The face has a few openings (closed → half → open). Each playback chunk's loudness picks
one; when playback is cancelled or finishes, the mouth closes. Slightly early motion is
acceptable for a terminal portrait; matching the PortAudio callback would couple the UI to
the device thread.
"""

from __future__ import annotations

import array
import math
from collections.abc import Callable
from typing import Final, final

from orvane_audio.client import Speaker

# RMS of s16le samples in [0, 1]; thresholds match the preview demo's feel.
_HALF: Final = 0.08
_OPEN: Final = 0.25


def opening_from_pcm(pcm: bytes, *, frames: int) -> int:
    """Map one wire-PCM chunk to a mouth frame index in `0 .. frames-1`."""
    if frames <= 1 or not pcm or len(pcm) % 2:
        return 0
    samples = array.array("h")
    samples.frombytes(pcm)
    if not samples:
        return 0
    mean_sq = sum(float(sample) * sample for sample in samples) / len(samples)
    level = math.sqrt(mean_sq) / 32768.0
    if level < _HALF:
        index = 0
    elif level < _OPEN:
        index = 1
    else:
        index = 2
    return min(index, frames - 1)


@final
class MouthSpeaker:
    """Forwards playback and tells `on_opening` which mouth frame to show."""

    def __init__(
        self,
        inner: Speaker,
        *,
        frames: int,
        on_opening: Callable[[int], None],
    ) -> None:
        """Bind `inner`; `frames` is how many mouth pictures the portrait has."""
        self._inner = inner
        self._frames = max(1, frames)
        self._on_opening = on_opening

    @property
    def playing(self) -> bool:
        """Whether queued audio is still to be heard."""
        return self._inner.playing

    def play(self, pcm: bytes) -> None:
        """Queue wire PCM and open the mouth to match its loudness."""
        self._on_opening(opening_from_pcm(pcm, frames=self._frames))
        self._inner.play(pcm)

    def cancel(self) -> None:
        """Silence playback and close the mouth."""
        self._on_opening(0)
        self._inner.cancel()

    async def drained(self) -> None:
        """Return once nothing is queued, then close the mouth."""
        await self._inner.drained()
        self._on_opening(0)
