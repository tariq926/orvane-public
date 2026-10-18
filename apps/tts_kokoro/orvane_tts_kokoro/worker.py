# SPDX-License-Identifier: GPL-3.0-or-later
"""The Kokoro voice worker: speak sentences with Kokoro, framed as 16 kHz audio (ADR 0031).

Kokoro-82M runs through sherpa-onnx, whose native library phonemises unknown words with espeak-ng
(GPL-3.0-or-later); that is why this is a separate program. The loop, the framing and the exit
codes are shared by every voice worker (`orvane.voice.tts_worker`); this program supplies only
the Kokoro voice.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import Final, Protocol

import numpy as np
from numpy.typing import NDArray

from orvane.voice.protocol import SAMPLE_RATE
from orvane.voice.resample import resample
from orvane.voice.tts_worker import run_worker

KOKORO_RATE: Final = 24_000
"""Kokoro's own output rate; the worker resamples to the wire's 16 kHz."""
_FULL_SCALE: Final = 32767


class Audio(Protocol):
    """What Kokoro returns for one sentence."""

    @property
    def samples(self) -> Sequence[float]:
        """The sentence as samples in [-1, 1] (a loud voice can overshoot slightly)."""
        ...

    @property
    def sample_rate(self) -> int:
        """Samples per second."""
        ...


class Tts(Protocol):
    """The part of `sherpa_onnx.OfflineTts` the worker uses."""

    def generate(self, text: str, sid: int = 0, speed: float = 1.0) -> Audio:
        """Return `text` spoken by speaker `sid`."""
        ...


class KokoroSpeaker:
    """Speaks with one Kokoro speaker and converts to the wire's 16-bit, 16 kHz audio."""

    def __init__(self, tts: Tts, *, speaker: int, speed: float = 1.0) -> None:
        """Speak with `speaker` of `tts`, at `speed` (1.0 is the voice's natural pace)."""
        self._tts = tts
        self._speaker = speaker
        self._speed = speed

    def speak(self, text: str) -> NDArray[np.int16]:
        """Return `text` spoken at 16 kHz; blank text is silence without running the model."""
        if not text.strip():
            return np.zeros(0, dtype=np.int16)
        audio = self._tts.generate(text, sid=self._speaker, speed=self._speed)
        floats = np.clip(np.asarray(audio.samples, dtype=np.float64), -1.0, 1.0)
        pcm = np.round(floats * _FULL_SCALE).astype(np.int16)
        return resample(pcm, audio.sample_rate, SAMPLE_RATE)


def _parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="orvane_tts_kokoro", description=__doc__)
    parser.add_argument("--model", type=Path, required=True, help="Kokoro's model.onnx")
    parser.add_argument("--voices", type=Path, required=True, help="The speakers' voices.bin")
    parser.add_argument("--tokens", type=Path, required=True, help="The phoneme tokens.txt")
    parser.add_argument("--lexicon", type=Path, required=True, help="The word lexicon")
    parser.add_argument("--data-dir", type=Path, required=True, help="espeak-ng's data folder")
    parser.add_argument("--speaker", type=int, required=True, help="The speaker id")
    parser.add_argument("--threads", type=int, required=True, help="CPU threads")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Load the Kokoro voice and serve the daemon; return the exit status."""
    args = _parse(argv)

    def load() -> KokoroSpeaker:
        import sherpa_onnx  # noqa: PLC0415 - imported late so tests and `--help` need no voice runtime

        config = sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(
                    model=str(args.model),
                    voices=str(args.voices),
                    tokens=str(args.tokens),
                    lexicon=str(args.lexicon),
                    data_dir=str(args.data_dir),
                ),
                num_threads=args.threads,
            )
        )
        if not config.validate():
            raise ValueError("the Kokoro voice files are incomplete")
        return KokoroSpeaker(sherpa_onnx.OfflineTts(config), speaker=args.speaker)

    return run_worker(load)
