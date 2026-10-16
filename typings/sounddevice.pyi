# Type stub for the part of python-sounddevice (MIT) Orvane uses; the module ships no types.
# Checked against sounddevice 0.5.6. Keep it to what `orvane_audio.devices` calls.
# Raw stream callbacks receive CFFI buffers; typed as `memoryview`, whose `len`, `bytes()` and
# slice assignment they support, which is all the adapters use.

from collections.abc import Callable
from types import TracebackType
from typing import Any, Self

class PortAudioError(Exception): ...

class CallbackFlags:
    @property
    def input_overflow(self) -> bool: ...
    @property
    def output_underflow(self) -> bool: ...
    def __bool__(self) -> bool: ...

class _RawStream:
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def close(self) -> None: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...

class RawInputStream(_RawStream):
    def __init__(
        self,
        samplerate: float | None = None,
        blocksize: int | None = None,
        device: int | str | None = None,
        channels: int | None = None,
        dtype: str | None = None,
        latency: float | str | None = None,
        callback: Callable[[memoryview, int, Any, CallbackFlags], None] | None = None,
    ) -> None: ...

class RawOutputStream(_RawStream):
    def __init__(
        self,
        samplerate: float | None = None,
        blocksize: int | None = None,
        device: int | str | None = None,
        channels: int | None = None,
        dtype: str | None = None,
        latency: float | str | None = None,
        callback: Callable[[memoryview, int, Any, CallbackFlags], None] | None = None,
    ) -> None: ...
