"""Fakes for the audio process: a scripted microphone, a detector, a speaker and a display."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import AsyncIterator
from typing import Final

from orvane_audio.errors import AudioDeviceError
from orvane_audio.vad import FRAME_BYTES, FRAME_SAMPLES

_SCALE: Final = 1000


def frame(probability: float, *, tag: int = 0) -> bytes:
    """A frame `FakeDetector` scores as `probability`; `tag` tells equal frames apart."""
    return struct.pack(
        f"<{FRAME_SAMPLES}h", round(probability * _SCALE), tag, *[0] * (FRAME_SAMPLES - 2)
    )


def tag_of(pcm: bytes) -> int:
    """The tag of a frame made by `frame`."""
    return int(struct.unpack_from("<h", pcm, 2)[0])


def split_frames(pcm: bytes) -> list[bytes]:
    """Cut sent audio back into frames."""
    assert len(pcm) % FRAME_BYTES == 0
    return [pcm[start : start + FRAME_BYTES] for start in range(0, len(pcm), FRAME_BYTES)]


class FakeMicrophone:
    """Yields frames the test feeds; `fail` makes capture stop with a device error."""

    def __init__(self) -> None:
        self._frames: asyncio.Queue[bytes | None] = asyncio.Queue()

    def feed(self, *frames: bytes) -> None:
        for item in frames:
            self._frames.put_nowait(item)

    @property
    def drained(self) -> bool:
        """Whether every fed frame has been taken by the client."""
        return self._frames.empty()

    def fail(self) -> None:
        self._frames.put_nowait(None)

    async def frames(self) -> AsyncIterator[bytes]:
        while True:
            item = await self._frames.get()
            if item is None:
                raise AudioDeviceError("the microphone stopped delivering audio")
            yield item


class FakeDetector:
    """Scores frames made by `frame`; counts resets."""

    def __init__(self) -> None:
        self.resets = 0
        self.scored = 0

    def probability(self, pcm: bytes) -> float:
        assert len(pcm) == FRAME_BYTES
        self.scored += 1
        return int(struct.unpack_from("<h", pcm)[0]) / _SCALE

    def reset(self) -> None:
        self.resets += 1


class FakeSpeaker:
    """Collects played audio; plays until the test calls `finish`."""

    def __init__(self) -> None:
        self.played: list[bytes] = []
        self.cancels = 0
        self._queued = False
        self._idle = asyncio.Event()
        self._idle.set()

    @property
    def playing(self) -> bool:
        return self._queued

    def play(self, pcm: bytes) -> None:
        self.played.append(pcm)
        self._queued = True
        self._idle.clear()

    def cancel(self) -> None:
        self.cancels += 1
        self._queued = False
        self._idle.set()

    def finish(self) -> None:
        """Everything queued has now been heard."""
        self._queued = False
        self._idle.set()

    async def drained(self) -> None:
        await self._idle.wait()


class FakeDisplay:
    """Records what would be shown, as (kind, text) pairs."""

    def __init__(self) -> None:
        self.shown: list[tuple[str, str]] = []

    def partial(self, text: str) -> None:
        self.shown.append(("partial", text))

    def final(self, text: str) -> None:
        self.shown.append(("final", text))

    def reply(self, text: str) -> None:
        self.shown.append(("reply", text))
