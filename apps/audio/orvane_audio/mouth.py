"""Drive the portrait's mouth from reply PCM as it plays.

Each playback chunk is split into short windows. Their loudness picks a mouth frame, and
those frames are scheduled on the event loop on the same timeline as the samples (so the
jaw moves with the voice you hear, not only once per socket message). Cancel clears the
timers and closes the mouth.
"""

from __future__ import annotations

import array
import asyncio
import math
from collections.abc import Callable
from typing import Final, final

from orvane.voice.protocol import BYTES_PER_SECOND
from orvane_audio.client import Speaker

# RMS of s16le samples in [0, 1].
_HALF: Final = 0.05
_OPEN: Final = 0.18
# 20 ms of 16 kHz mono s16le.
_WINDOW_BYTES: Final = 640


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
    """Forwards playback and schedules mouth openings along the chunk's timeline."""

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
        self._timers: list[asyncio.TimerHandle] = []

    @property
    def playing(self) -> bool:
        """Whether queued audio is still to be heard."""
        return self._inner.playing

    def play(self, pcm: bytes) -> None:
        """Queue wire PCM and schedule mouth openings for each short window in it."""
        self._inner.play(pcm)
        if not pcm:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._on_opening(opening_from_pcm(pcm, frames=self._frames))
            return
        # Roughly align with hearing: skip the audio already queued before this chunk.
        # We only know "something is playing"; schedule from now, which is close enough
        # when the queue stays short.
        offset_s = 0.0
        step = _WINDOW_BYTES
        for start in range(0, len(pcm), step):
            window = pcm[start : start + step]
            opening = opening_from_pcm(window, frames=self._frames)
            delay = offset_s
            handle = loop.call_later(delay, self._on_opening, opening)
            self._timers.append(handle)
            offset_s += len(window) / BYTES_PER_SECOND

    def cancel(self) -> None:
        """Silence playback, drop pending mouth timers, and close the mouth."""
        self._clear_timers()
        self._on_opening(0)
        self._inner.cancel()

    async def drained(self) -> None:
        """Return once nothing is queued, then close the mouth."""
        await self._inner.drained()
        self._clear_timers()
        self._on_opening(0)

    def _clear_timers(self) -> None:
        for handle in self._timers:
            handle.cancel()
        self._timers.clear()
