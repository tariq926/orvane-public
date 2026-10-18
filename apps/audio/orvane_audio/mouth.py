"""Drive the portrait's mouth from reply PCM as it plays.

Playback PCM is split into short windows. Each window's loudness and articulation pick a target
openness; that target is smoothed (fast attack, slower release) and mapped to the portrait's
mouth frames so the jaw moves continuously with speech, not in a few open/close steps. Timers
follow the same timeline as the audio queue across bursts of TTS chunks.
"""

from __future__ import annotations

import array
import asyncio
import itertools
import math
from collections.abc import Callable
from typing import Final, final

from orvane.voice.protocol import BYTES_PER_SECOND
from orvane_audio.client import Speaker

# 10 ms of 16 kHz mono s16le — finer steps than one video frame, still cheap to analyze.
_WINDOW_BYTES: Final = 320
# Exponential smoothing toward each window's target (attack / release).
_ATTACK: Final = 0.72
_RELEASE: Final = 0.38
# Peak + RMS blend weights (peaks track consonants; RMS tracks vowel energy).
_PEAK_WEIGHT: Final = 0.45
_SILENCE_FLOOR: Final = 1e-5


def _samples(pcm: bytes) -> array.array[int]:
    data = array.array("h")
    data.frombytes(pcm)
    return data


def speech_level_from_pcm(pcm: bytes) -> float:
    """Map one window of wire PCM to mouth openness in ``[0, 1]``."""
    if not pcm or len(pcm) % 2:
        return 0.0
    samples = _samples(pcm)
    if not samples:
        return 0.0
    peak = max(abs(float(s)) for s in samples) / 32768.0
    mean_sq = sum(float(s) * s for s in samples) / len(samples)
    rms = math.sqrt(mean_sq) / 32768.0
    energy = _PEAK_WEIGHT * peak + (1.0 - _PEAK_WEIGHT) * rms
    if energy < _SILENCE_FLOOR:
        return 0.0
    # Log-like curve: quiet speech still opens the mouth; loud speech saturates gently.
    openness = min(1.0, math.log1p(energy * 24.0) / math.log1p(24.0))
    # Zero-crossing rate: consonants / fricatives stay a little less open at the same energy.
    crossings = sum(1 for left, right in itertools.pairwise(samples) if (left >= 0) != (right >= 0))
    zcr = crossings / max(len(samples) - 1, 1)
    openness *= 1.0 - 0.4 * min(1.0, zcr * 5.0)
    return max(0.0, min(1.0, openness))


def opening_from_pcm(pcm: bytes, *, frames: int) -> int:
    """Map one wire-PCM chunk to a mouth frame index in ``0 .. frames-1``."""
    if frames <= 1:
        return 0
    level = speech_level_from_pcm(pcm)
    return min(frames - 1, round(level * (frames - 1)))


@final
class MouthSpeaker:
    """Forwards playback and schedules mouth openings along the chunk's timeline."""

    def __init__(
        self,
        inner: Speaker,
        *,
        frames: int,
        on_opening: Callable[[int], None],
        on_playback_end: Callable[[], None] | None = None,
    ) -> None:
        """Bind ``inner``; ``frames`` is how many mouth pictures the portrait has."""
        self._inner = inner
        self._frames = max(1, frames)
        self._on_opening = on_opening
        self._on_playback_end = on_playback_end
        self._timers: list[asyncio.TimerHandle] = []
        self._timeline_end = 0.0
        self._smoothed = 0.0
        self._last_index = 0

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
            self._push_level(speech_level_from_pcm(pcm))
            return
        now = loop.time()
        start_at = max(now, self._timeline_end)
        offset_s = 0.0
        step = _WINDOW_BYTES
        for start in range(0, len(pcm), step):
            window = pcm[start : start + step]
            target = speech_level_from_pcm(window)
            delay = (start_at + offset_s) - now
            handle = loop.call_later(delay, self._push_level, target)
            self._timers.append(handle)
            offset_s += len(window) / BYTES_PER_SECOND
        self._timeline_end = start_at + offset_s

    def cancel(self) -> None:
        """Silence playback, drop pending mouth timers, and close the mouth."""
        self._clear_timers()
        try:
            self._timeline_end = asyncio.get_running_loop().time()
        except RuntimeError:
            self._timeline_end = 0.0
        self._smoothed = 0.0
        self._last_index = 0
        self._on_opening(0)
        self._inner.cancel()
        if self._on_playback_end is not None:
            self._on_playback_end()

    async def drained(self) -> None:
        """Return once nothing is queued, then close the mouth."""
        await self._inner.drained()
        self._clear_timers()
        try:
            self._timeline_end = asyncio.get_running_loop().time()
        except RuntimeError:
            self._timeline_end = 0.0
        self._smoothed = 0.0
        self._last_index = 0
        self._on_opening(0)
        if self._on_playback_end is not None:
            self._on_playback_end()

    def _push_level(self, target: float) -> None:
        """Smooth ``target`` openness and repaint when the frame index changes."""
        if target > self._smoothed:
            self._smoothed += (target - self._smoothed) * _ATTACK
        else:
            self._smoothed += (target - self._smoothed) * _RELEASE
        index = min(self._frames - 1, round(self._smoothed * (self._frames - 1)))
        if index == self._last_index:
            return
        self._last_index = index
        self._on_opening(index)

    def _clear_timers(self) -> None:
        for handle in self._timers:
            handle.cancel()
        self._timers.clear()
