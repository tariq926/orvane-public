# SPDX-License-Identifier: GPL-3.0-or-later
"""The Piper voice worker: speak sentences with Piper, framed as 16 kHz audio (ADR 0013).

The loop, the framing and the exit codes are shared by every voice worker
(`orvane.voice.tts_worker`); this program supplies only the Piper voice.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Protocol

import numpy as np
from numpy.typing import NDArray

from orvane.voice.protocol import SAMPLE_RATE
from orvane.voice.resample import resample
from orvane.voice.tts_worker import run_worker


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


def _parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="orvane_tts_piper", description=__doc__)
    parser.add_argument("--model", type=Path, required=True, help="The voice's .onnx file")
    parser.add_argument("--config", type=Path, required=True, help="The voice's .onnx.json file")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Load the Piper voice and serve the daemon; return the exit status."""
    args = _parse(argv)

    def load() -> PiperSpeaker:
        from piper import PiperVoice  # noqa: PLC0415 - imported late so tests and `--help` need no voice runtime

        return PiperSpeaker(PiperVoice.load(args.model, config_path=args.config))

    return run_worker(load)
