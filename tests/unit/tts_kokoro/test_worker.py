"""The Kokoro worker: its voice adapter and entry point (the loop is `orvane.voice.tts_worker`)."""

from __future__ import annotations

import io
import sys
import types
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
import pytest
from orvane_tts_kokoro import worker
from orvane_tts_kokoro.worker import KOKORO_RATE, KokoroSpeaker

from orvane.voice import tts_worker
from orvane.voice.protocol import SAMPLE_RATE
from orvane.voice.tts_pipe import PipeKind, encode_pipe_frame, read_pipe_frame_from
from orvane.voice.tts_worker import EXIT_LOAD_FAILED, EXIT_OK


@dataclass(frozen=True)
class _Audio:
    samples: Sequence[float]
    sample_rate: int = KOKORO_RATE


@dataclass
class _Tts:
    """Says any sentence as `samples`, and records how it was asked."""

    samples: Sequence[float] = (0.0,) * KOKORO_RATE
    asked: list[tuple[str, int, float]] = field(default_factory=list)

    def generate(self, text: str, sid: int = 0, speed: float = 1.0) -> _Audio:
        self.asked.append((text, sid, speed))
        return _Audio(self.samples)


# The Kokoro speaker


def test_a_sentence_is_spoken_by_the_chosen_speaker_at_the_wire_rate() -> None:
    tts = _Tts()

    spoken = KokoroSpeaker(tts, speaker=16).speak("Hello there.")

    assert tts.asked == [("Hello there.", 16, 1.0)]
    assert spoken.dtype == np.int16
    assert len(spoken) == KOKORO_RATE * SAMPLE_RATE // KOKORO_RATE


def test_loud_peaks_are_clipped_not_wrapped() -> None:
    # A loud 200 Hz tone, overshooting full scale by 70%: well inside the speech band.
    tts = _Tts(samples=tuple(1.7 * np.sin(2 * np.pi * 200 * np.arange(4800) / KOKORO_RATE)))

    spoken = KokoroSpeaker(tts, speaker=16).speak("Loud.")

    # A wrapped sample would flip sign; a clipped one stays near full scale with its own sign.
    assert spoken.max() > 30_000
    assert spoken.min() < -30_000


@pytest.mark.parametrize("text", ["", "   ", "\n"])
def test_nothing_to_say_is_empty_audio_without_running_the_model(text: str) -> None:
    tts = _Tts()

    assert len(KokoroSpeaker(tts, speaker=16).speak(text)) == 0
    assert tts.asked == []


# The entry point


_ARGS = [
    "--model",
    "/m/model.onnx",
    "--voices",
    "/m/voices.bin",
    "--tokens",
    "/m/tokens.txt",
    "--lexicon",
    "/m/lexicon-us-en.txt",
    "--data-dir",
    "/m/espeak-ng-data",
    "--speaker",
    "16",
    "--threads",
    "4",
]


@pytest.fixture
def pipes(monkeypatch: pytest.MonkeyPatch) -> tuple[io.BytesIO, io.BytesIO]:
    """The worker's stdin and frame output, without touching the test process's descriptors."""
    stdin, frames = io.BytesIO(), io.BytesIO()
    monkeypatch.setattr(tts_worker, "claim_stdout", lambda: frames)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(stdin))
    return stdin, frames


class _Recorded:
    """A stand-in config class: keeps the keyword arguments it was built with."""

    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs


def _fake_sherpa(monkeypatch: pytest.MonkeyPatch, *, valid: bool = True) -> list[_Recorded]:
    """Make `import sherpa_onnx` find stand-ins; return the configs `OfflineTts` was given."""
    built: list[_Recorded] = []

    class _Config(_Recorded):
        def validate(self) -> bool:
            return valid

    def offline_tts(config: _Recorded) -> _Tts:
        built.append(config)
        return _Tts()

    module = types.SimpleNamespace(
        OfflineTtsKokoroModelConfig=_Recorded,
        OfflineTtsModelConfig=_Recorded,
        OfflineTtsConfig=_Config,
        OfflineTts=offline_tts,
    )
    monkeypatch.setitem(sys.modules, "sherpa_onnx", module)
    return built


def _frames(output: bytes) -> list[PipeKind]:
    source = io.BytesIO(output)
    kinds = []
    while (frame := read_pipe_frame_from(source)) is not None:
        kinds.append(frame[0])
    return kinds


def test_main_loads_exactly_the_given_files_and_serves(
    monkeypatch: pytest.MonkeyPatch, pipes: tuple[io.BytesIO, io.BytesIO]
) -> None:
    stdin, frames = pipes
    stdin.write(encode_pipe_frame(PipeKind.SPEAK, b"hi"))
    stdin.seek(0)
    built = _fake_sherpa(monkeypatch)

    assert worker.main(_ARGS) == EXIT_OK

    (config,) = built
    model = config.kwargs["model"]
    assert isinstance(model, _Recorded)
    assert model.kwargs["num_threads"] == 4
    kokoro = model.kwargs["kokoro"]
    assert isinstance(kokoro, _Recorded)
    assert kokoro.kwargs == {
        "model": "/m/model.onnx",
        "voices": "/m/voices.bin",
        "tokens": "/m/tokens.txt",
        "lexicon": "/m/lexicon-us-en.txt",
        "data_dir": "/m/espeak-ng-data",
    }
    assert _frames(frames.getvalue()) == [PipeKind.READY, PipeKind.AUDIO, PipeKind.END]


def test_incomplete_voice_files_never_say_ready(
    monkeypatch: pytest.MonkeyPatch, pipes: tuple[io.BytesIO, io.BytesIO]
) -> None:
    _, frames = pipes
    built = _fake_sherpa(monkeypatch, valid=False)

    assert worker.main(_ARGS) == EXIT_LOAD_FAILED
    assert built == []
    assert frames.getvalue() == b""
