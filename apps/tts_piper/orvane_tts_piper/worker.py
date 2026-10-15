# SPDX-License-Identifier: GPL-3.0-or-later
"""The worker loop: read sentences, speak them with Piper, write framed 16 kHz audio.

The daemon is the only peer. The worker writes nothing but frames to its output; anything a
library prints goes to stderr, which the daemon discards. A sentence Piper cannot speak gets a
`FAILED` frame and the loop carries on; a malformed request ends the worker, and the daemon
starts a new one.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import BinaryIO, Final, Protocol

import numpy as np
from numpy.typing import NDArray

from orvane.voice.errors import ProtocolError
from orvane.voice.protocol import SAMPLE_RATE
from orvane.voice.tts_pipe import (
    MAX_AUDIO_FRAME_BYTES,
    PipeKind,
    encode_pipe_frame,
    read_pipe_frame_from,
)
from orvane_tts_piper.resample import resample

EXIT_OK: Final = 0
EXIT_LOAD_FAILED: Final = 2
EXIT_PROTOCOL: Final = 3


class Speaker(Protocol):
    """Turns one sentence into 16 kHz, 16-bit mono samples."""

    def speak(self, text: str) -> NDArray[np.int16]:
        """Return `text` spoken."""
        ...


class Chunk(Protocol):
    """What Piper yields per phrase."""

    @property
    def sample_rate(self) -> int:
        """Samples per second of this phrase."""
        ...

    @property
    def audio_int16_array(self) -> NDArray[np.int16]:
        """The phrase as 16-bit mono samples."""
        ...


class Voice(Protocol):
    """The part of `piper.PiperVoice` the worker uses."""

    def synthesize(self, text: str) -> Iterable[Chunk]:
        """Yield `text` spoken, phrase by phrase."""
        ...


class PiperSpeaker:
    """Speaks with a Piper voice and resamples to the wire rate."""

    def __init__(self, voice: Voice) -> None:
        """Speak with `voice`."""
        self._voice = voice

    def speak(self, text: str) -> NDArray[np.int16]:
        """Return `text` spoken at 16 kHz; phrases are joined before resampling."""
        chunks = list(self._voice.synthesize(text))
        if not chunks:
            return np.zeros(0, dtype=np.int16)
        rates = {chunk.sample_rate for chunk in chunks}
        if len(rates) != 1:
            raise ValueError("a voice changed sample rate within a sentence")
        joined = np.concatenate([chunk.audio_int16_array for chunk in chunks])
        return resample(joined, rates.pop(), SAMPLE_RATE)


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


def _parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="orvane_tts_piper", description=__doc__)
    parser.add_argument("--model", type=Path, required=True, help="The voice's .onnx file")
    parser.add_argument("--config", type=Path, required=True, help="The voice's .onnx.json file")
    return parser.parse_args(argv)


def _claim_stdout() -> BinaryIO:
    """Keep the real stdout for frames and point file descriptor 1 at stderr for stray prints."""
    frames = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    return frames


def main(argv: Sequence[str] | None = None) -> int:
    """Load the voice and serve the daemon; return the exit status."""
    args = _parse(argv)
    frames = _claim_stdout()
    try:
        from piper import PiperVoice  # noqa: PLC0415 - imported late so tests and `--help` need no voice runtime

        voice = PiperVoice.load(args.model, config_path=args.config)
    except Exception:  # noqa: BLE001 - any load failure means no READY frame; the daemon reports voice unavailable
        return EXIT_LOAD_FAILED
    try:
        serve(PiperSpeaker(voice), sys.stdin.buffer, frames)
    except ProtocolError:
        return EXIT_PROTOCOL
    return EXIT_OK
