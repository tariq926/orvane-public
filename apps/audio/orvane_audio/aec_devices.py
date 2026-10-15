"""Wrap microphone and speaker so software AEC sees playback as its reference."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import final

from orvane_audio.client import Microphone, Speaker
from orvane_audio.software_aec import SoftwareEchoCanceller


@final
class AecMicrophone:
    """Yields frames after the in-process canceller removes the speaker's echo."""

    def __init__(self, inner: Microphone, canceller: SoftwareEchoCanceller) -> None:
        """Bind `inner` and `canceller`."""
        self._inner = inner
        self._canceller = canceller

    def frames(self) -> AsyncIterator[bytes]:
        """Yield cancelled frames."""
        return self._cancelled()

    async def _cancelled(self) -> AsyncIterator[bytes]:
        async for frame in self._inner.frames():
            yield self._canceller.process(frame)


@final
class AecSpeaker:
    """Forwards playback and feeds every block to the canceller as reference."""

    def __init__(self, inner: Speaker, canceller: SoftwareEchoCanceller) -> None:
        """Bind `inner` and `canceller`."""
        self._inner = inner
        self._canceller = canceller

    @property
    def playing(self) -> bool:
        """Whether queued audio is still to be heard."""
        return self._inner.playing

    def play(self, pcm: bytes) -> None:
        """Queue wire PCM and remember it for echo cancellation."""
        self._canceller.push_reference(pcm)
        self._inner.play(pcm)

    def cancel(self) -> None:
        """Silence playback now and drop everything queued."""
        self._inner.cancel()

    async def drained(self) -> None:
        """Return once nothing is queued."""
        await self._inner.drained()
