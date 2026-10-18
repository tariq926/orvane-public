"""A stand-in text to speech worker, run as a real subprocess by the `SpeechWorker` tests.

`python tts_worker.py MODE [STATE_FILE]`. `ok` runs the real worker loop with a fake voice that
says each character as one sample of value 7 and refuses the sentence "fail"; every other mode
misbehaves in one specific way. `crash-once` crashes on its first sentence, records that in
STATE_FILE, and behaves like `ok` in every later process.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from orvane.voice.tts_pipe import (
    MAX_AUDIO_FRAME_BYTES,
    PipeKind,
    encode_pipe_frame,
    read_pipe_frame_from,
)

SAMPLE_VALUE = 7
_FOREVER_S = 60.0
_OVERSIZE_FRAMES = 61

Behaviour = Callable[[BinaryIO, BinaryIO], int]


def _send(sink: BinaryIO, *frames: bytes) -> None:
    sink.write(b"".join(frames))
    sink.flush()


def _hang() -> int:
    time.sleep(_FOREVER_S)
    return 0


def _ready_then_read(source: BinaryIO, sink: BinaryIO) -> None:
    _send(sink, encode_pipe_frame(PipeKind.READY))
    read_pipe_frame_from(source)


def _ok(source: BinaryIO, sink: BinaryIO) -> int:
    # Imported here so the misbehaving modes start without loading numpy.
    import numpy as np
    from numpy.typing import NDArray

    from orvane.voice.tts_worker import serve

    class _Speaker:
        def speak(self, text: str) -> NDArray[np.int16]:
            if text == "fail":
                raise RuntimeError("the fake voice refuses this sentence")
            return np.full(len(text), SAMPLE_VALUE, dtype=np.int16)

    serve(_Speaker(), source, sink)
    return 0


def _silent(source: BinaryIO, sink: BinaryIO) -> int:
    return _hang()


def _exit(source: BinaryIO, sink: BinaryIO) -> int:
    return 1


def _wrong_first(source: BinaryIO, sink: BinaryIO) -> int:
    _send(sink, encode_pipe_frame(PipeKind.END))
    return _hang()


def _garbage(source: BinaryIO, sink: BinaryIO) -> int:
    _send(sink, b"\xff\x00\x00\x00\x00")
    return _hang()


def _crash(source: BinaryIO, sink: BinaryIO) -> int:
    _ready_then_read(source, sink)
    return 1


def _stall(source: BinaryIO, sink: BinaryIO) -> int:
    _ready_then_read(source, sink)
    return _hang()


def _unexpected(source: BinaryIO, sink: BinaryIO) -> int:
    _ready_then_read(source, sink)
    _send(sink, encode_pipe_frame(PipeKind.READY))
    return _hang()


def _oversize(source: BinaryIO, sink: BinaryIO) -> int:
    _ready_then_read(source, sink)
    audio = encode_pipe_frame(PipeKind.AUDIO, bytes(MAX_AUDIO_FRAME_BYTES))
    _send(sink, *([audio] * _OVERSIZE_FRAMES), encode_pipe_frame(PipeKind.END))
    return _hang()


def _stubborn(source: BinaryIO, sink: BinaryIO) -> int:
    _send(sink, encode_pipe_frame(PipeKind.READY))
    while read_pipe_frame_from(source) is not None:
        pass
    return _hang()


BEHAVIOURS: dict[str, Behaviour] = {
    "ok": _ok,
    "silent": _silent,
    "exit": _exit,
    "wrong-first": _wrong_first,
    "garbage": _garbage,
    "crash": _crash,
    "hang": _stall,
    "unexpected": _unexpected,
    "oversize": _oversize,
    "stubborn": _stubborn,
}


def main(mode: str, state: Path | None) -> int:
    if mode == "crash-once":
        assert state is not None
        first = not state.exists()
        state.touch()
        mode = "crash" if first else "ok"
    return BEHAVIOURS[mode](sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], Path(sys.argv[2]) if len(sys.argv) > 2 else None))
