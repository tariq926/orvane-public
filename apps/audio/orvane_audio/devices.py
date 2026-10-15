"""The microphone and speaker, through PortAudio via sounddevice (ADR 0014).

PortAudio calls back on its own real-time thread. The callbacks only copy bytes and hand them
to the event loop with `call_soon_threadsafe` (capture), or take bytes from a lock-guarded
buffer (playback); they never block, log or raise.

`sounddevice` is imported only when a stream is opened: importing it loads the system PortAudio
library, which a machine without audio hardware (a CI runner) may not have.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Callable
from types import TracebackType
from typing import TYPE_CHECKING, Any, Final, Protocol, Self, final

from orvane.common.log import get_logger
from orvane.voice.protocol import BYTES_PER_SECOND, SAMPLE_RATE
from orvane_audio.errors import AudioDeviceError
from orvane_audio.vad import FRAME_BYTES, FRAME_SAMPLES

if TYPE_CHECKING:
    from sounddevice import CallbackFlags

_log = get_logger(__name__)

CAPTURE_QUEUE_FRAMES: Final = 32
"""About one second of frames; if the loop falls further behind, the oldest are dropped."""
CAPTURE_STALL_S: Final = 2.0
"""Capture delivering nothing for this long means the device has gone."""
MAX_QUEUED_PLAYBACK_BYTES: Final = 120 * BYTES_PER_SECOND
_SILENCE: Final = b"\x00"


class AudioStream(Protocol):
    """A running PortAudio stream."""

    def stop(self) -> None:
        """Stop calling back, after pending buffers play."""
        ...

    def close(self) -> None:
        """Release the device."""
        ...


StreamCallback = Callable[[memoryview, int, Any, "CallbackFlags"], None]
OpenStream = Callable[[str | None, StreamCallback], AudioStream]
"""Opens and starts a mono 16 kHz 16-bit stream, one frame per callback, on a device
(None for the default)."""


def open_input_stream(device: str | None, callback: StreamCallback) -> AudioStream:
    """Open and start a capture stream on `device`.

    Raises:
        AudioDeviceError: PortAudio is missing, or the device cannot be opened or started.
    """
    return _open("input", device, callback)


def open_output_stream(device: str | None, callback: StreamCallback) -> AudioStream:
    """Open and start a playback stream on `device`.

    Raises:
        AudioDeviceError: PortAudio is missing, or the device cannot be opened or started.
    """
    return _open("output", device, callback)


def _open(direction: str, device: str | None, callback: StreamCallback) -> AudioStream:
    try:
        import sounddevice  # noqa: PLC0415 - loads the system PortAudio library; see the module docstring
    except OSError as err:
        raise AudioDeviceError("the PortAudio library is not installed") from err
    stream_type = (
        sounddevice.RawInputStream if direction == "input" else sounddevice.RawOutputStream
    )
    try:
        stream = stream_type(
            samplerate=SAMPLE_RATE,
            blocksize=FRAME_SAMPLES,
            device=device,
            channels=1,
            dtype="int16",
            latency="low",
            callback=callback,
        )
    except (sounddevice.PortAudioError, ValueError) as err:
        raise AudioDeviceError(f"the {direction} device could not be opened") from err
    try:
        stream.start()
    except sounddevice.PortAudioError as err:
        stream.close()
        raise AudioDeviceError(f"the {direction} device could not be started") from err
    return stream


def _shut(stream: AudioStream) -> None:
    stream.stop()
    stream.close()


@final
class SoundDeviceMicrophone:
    """Captures detection frames; use as an async context manager around `frames`."""

    def __init__(
        self,
        *,
        device: str | None = None,
        open_stream: OpenStream = open_input_stream,
        stall_s: float = CAPTURE_STALL_S,
    ) -> None:
        """Prepare to capture; the device opens on entry.

        Args:
            device: A PortAudio device name, or None for the default.
            open_stream: Opens the capture stream; replaced in tests.
            stall_s: Seconds without audio after which capture counts as failed.
        """
        self._device = device
        self._open_stream = open_stream
        self._stall_s = stall_s
        self._stream: AudioStream | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending = bytearray()
        self._frames: asyncio.Queue[bytes] = asyncio.Queue(CAPTURE_QUEUE_FRAMES)
        self._dropped = 0

    async def __aenter__(self) -> Self:
        """Open and start the capture stream.

        Raises:
            AudioDeviceError: The device cannot be opened or started.
        """
        self._loop = asyncio.get_running_loop()
        self._stream = self._open_stream(self._device, self._callback)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Stop capture and release the device."""
        if self._stream is not None:
            _shut(self._stream)
            self._stream = None

    async def frames(self) -> AsyncIterator[bytes]:
        """Yield captured frames in order; the oldest are dropped if the loop falls behind.

        Raises:
            AudioDeviceError: Capture delivered nothing for the stall time.
        """
        while True:
            try:
                async with asyncio.timeout(self._stall_s):
                    frame = await self._frames.get()
            except TimeoutError as err:
                raise AudioDeviceError("the microphone stopped delivering audio") from err
            yield frame

    def _callback(
        self, indata: memoryview, _frames: int, _time: object, _status: CallbackFlags
    ) -> None:
        """On PortAudio's thread: copy and hand over; nothing else."""
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._receive, bytes(indata))

    def _receive(self, data: bytes) -> None:
        """On the loop: cut the stream into frames and queue them."""
        self._pending += data
        while len(self._pending) >= FRAME_BYTES:
            frame = bytes(self._pending[:FRAME_BYTES])
            del self._pending[:FRAME_BYTES]
            if self._frames.full():
                self._frames.get_nowait()
                self._dropped += 1
                if self._dropped % CAPTURE_QUEUE_FRAMES == 1:
                    _log.warning("audio.capture_dropped", frames=self._dropped)
            self._frames.put_nowait(frame)


@final
class SoundDevicePlayer:
    """Plays reply audio; use as an async context manager. Methods are called from the loop."""

    def __init__(
        self,
        *,
        device: str | None = None,
        open_stream: OpenStream = open_output_stream,
        max_queued_bytes: int = MAX_QUEUED_PLAYBACK_BYTES,
    ) -> None:
        """Prepare to play; the device opens on entry.

        Args:
            device: A PortAudio device name, or None for the default.
            open_stream: Opens the playback stream; replaced in tests.
            max_queued_bytes: Audio beyond this much queued is dropped, not buffered.
        """
        self._device = device
        self._open_stream = open_stream
        self._max_queued_bytes = max_queued_bytes
        self._stream: AudioStream | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self._queued = bytearray()
        """Guarded by `_lock`: shared with PortAudio's thread."""
        self._idle = asyncio.Event()
        self._idle.set()

    async def __aenter__(self) -> Self:
        """Open and start the playback stream, which plays silence until given audio.

        Raises:
            AudioDeviceError: The device cannot be opened or started.
        """
        self._loop = asyncio.get_running_loop()
        self._stream = self._open_stream(self._device, self._callback)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Drop queued audio, stop playback and release the device."""
        self.cancel()
        if self._stream is not None:
            _shut(self._stream)
            self._stream = None

    @property
    def playing(self) -> bool:
        """Whether queued audio is still to be heard."""
        with self._lock:
            return bool(self._queued)

    def play(self, pcm: bytes) -> None:
        """Queue `pcm`; if the queue is full it is dropped, with a warning."""
        with self._lock:
            if len(self._queued) + len(pcm) > self._max_queued_bytes:
                full = True
            else:
                full = False
                self._queued += pcm
        if full:
            _log.warning("audio.playback_dropped", bytes=len(pcm))
        elif pcm:
            self._idle.clear()

    def cancel(self) -> None:
        """Silence playback now and drop everything queued."""
        with self._lock:
            self._queued.clear()
        self._idle.set()

    async def drained(self) -> None:
        """Return once nothing is queued."""
        await self._idle.wait()

    def _callback(
        self, outdata: memoryview, _frames: int, _time: object, _status: CallbackFlags
    ) -> None:
        """On PortAudio's thread: fill the whole buffer, with silence after the queued audio."""
        size = len(outdata)
        with self._lock:
            taken = bytes(self._queued[:size])
            del self._queued[:size]
            emptied = bool(taken) and not self._queued
        outdata[: len(taken)] = taken
        outdata[len(taken) :] = _SILENCE * (size - len(taken))
        loop = self._loop
        if emptied and loop is not None:
            loop.call_soon_threadsafe(self._settle)

    def _settle(self) -> None:
        """On the loop: mark idle unless more audio was queued since the buffer emptied."""
        if not self.playing:
            self._idle.set()
