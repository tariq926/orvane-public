"""The worker side of the text-to-speech pipe, shared by every voice worker program (ADR 0013).

A voice worker is a separate program the daemon starts (`orvane_tts_piper`, `orvane_tts_kokoro`).
Each supplies only how to load its voice; this module runs the rest: it claims stdout for frames,
announces `READY`, answers every `SPEAK` with the whole sentence's audio, and maps failures to
exit codes the daemon understands.

The daemon is the only peer. The worker writes nothing but frames to its output; anything a
library prints goes to stderr, which the daemon discards. A sentence the voice cannot speak gets a
`FAILED` frame and the loop carries on; a malformed request ends the worker, and the daemon starts
a new one.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from typing import BinaryIO, Final, Protocol

import numpy as np
from numpy.typing import NDArray

from orvane.voice.errors import ProtocolError
from orvane.voice.tts_pipe import (
    MAX_AUDIO_FRAME_BYTES,
    PipeKind,
    encode_pipe_frame,
    read_pipe_frame_from,
)

EXIT_OK: Final = 0
EXIT_LOAD_FAILED: Final = 2
EXIT_PROTOCOL: Final = 3


class Speaker(Protocol):
    """Turns one sentence into 16 kHz, 16-bit mono samples."""

    def speak(self, text: str) -> NDArray[np.int16]:
        """Return `text` spoken."""
        ...


def run_worker(load: Callable[[], Speaker]) -> int:
    """Claim stdout, load the voice, and serve the daemon until its input ends.

    Args:
        load: Builds the speaker. It is called after stdout is claimed, so a library that prints
            while loading cannot corrupt the frame stream, and it imports the voice runtime
            itself, so tests and `--help` need none.

    Returns:
        `EXIT_OK` when the input ends, `EXIT_LOAD_FAILED` when the voice would not load (no
        `READY` was sent), or `EXIT_PROTOCOL` when the daemon sent a malformed request.
    """
    frames = claim_stdout()
    try:
        speaker = load()
    except Exception:  # noqa: BLE001 - any load failure means no READY frame; the daemon reports voice unavailable
        return EXIT_LOAD_FAILED
    try:
        serve(speaker, sys.stdin.buffer, frames)
    except ProtocolError:
        return EXIT_PROTOCOL
    return EXIT_OK


def serve(speaker: Speaker, source: BinaryIO, sink: BinaryIO) -> None:
    """Announce readiness, then answer every `SPEAK` until the input ends.

    Raises:
        ProtocolError: The daemon sent something other than a well-formed sentence.
    """
    _write(sink, encode_pipe_frame(PipeKind.READY))
    while (frame := read_pipe_frame_from(source)) is not None:
        kind, body = frame
        if kind is not PipeKind.SPEAK:
            raise ProtocolError("the worker only accepts sentences")
        _write(sink, _answer(speaker, _sentence(body)))


def claim_stdout() -> BinaryIO:
    """Keep the real stdout for frames and point file descriptor 1 at stderr for stray prints."""
    frames = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    return frames


def _sentence(body: bytes) -> str:
    try:
        return body.decode("utf-8")
    except UnicodeDecodeError:
        pass
    raise ProtocolError("a sentence must be UTF-8")


def _answer(speaker: Speaker, text: str) -> bytes:
    """Frame the whole sentence, so a failure midway never leaves partial audio on the pipe."""
    try:
        samples = speaker.speak(text)
    except Exception:  # noqa: BLE001 - the worker is a crash boundary: any synthesis failure is reported as FAILED and the next sentence still works
        return encode_pipe_frame(PipeKind.FAILED)
    pcm = samples.astype("<i2").tobytes()
    frames = [
        encode_pipe_frame(PipeKind.AUDIO, pcm[start : start + MAX_AUDIO_FRAME_BYTES])
        for start in range(0, len(pcm), MAX_AUDIO_FRAME_BYTES)
    ]
    return b"".join([*frames, encode_pipe_frame(PipeKind.END)])


def _write(sink: BinaryIO, data: bytes) -> None:
    sink.write(data)
    sink.flush()
