"""Silero voice activity detection: loading, the recurrent stream, and the real model."""

from __future__ import annotations

import asyncio
import math
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime
import pytest
from fakes.model_files import ONNX_BYTES, downloaded_model, verified_stand_in

from orvane.voice.errors import SpeechEngineError
from orvane.voice.protocol import SAMPLE_RATE
from orvane.voice.text_to_speech import PIPER_VOICE_MODEL_ID, SpeechWorker, worker_command
from orvane_audio.vad import (
    CONTEXT_SAMPLES,
    FRAME_BYTES,
    FRAME_SAMPLES,
    SILERO_FILE,
    SILERO_MODEL_ID,
    SileroVad,
)

STATE_SHAPE = (2, 1, 128)


@dataclass(frozen=True)
class _Node:
    name: str


class _FakeSession:
    """Records every run; returns a fixed probability and a state that counts calls."""

    def __init__(
        self, probability: float = 0.25, inputs: tuple[str, ...] = ("input", "state", "sr")
    ) -> None:
        self.probability = probability
        self.inputs = inputs
        self.feeds: list[dict[str, Any]] = []

    def get_inputs(self) -> list[_Node]:
        return [_Node(name) for name in self.inputs]

    def run(self, _outputs: object, feed: dict[str, Any]) -> list[Any]:
        self.feeds.append({name: np.array(value, copy=True) for name, value in feed.items()})
        state = feed["state"] + 1.0
        return [np.array([[self.probability]], dtype=np.float32), state]


def _frame(*samples: int) -> bytes:
    padded = list(samples) + [0] * (FRAME_SAMPLES - len(samples))
    return struct.pack(f"<{FRAME_SAMPLES}h", *padded)


def _vad(session: _FakeSession) -> SileroVad:
    return SileroVad(session)


@pytest.fixture
def silero(tmp_path: Path) -> Any:
    return verified_stand_in(tmp_path, {SILERO_FILE: ONNX_BYTES}, SILERO_MODEL_ID)


def test_load_opens_the_verified_file_on_one_cpu_thread(silero: Any) -> None:
    opened: list[tuple[str, onnxruntime.SessionOptions]] = []

    def factory(path: str, options: onnxruntime.SessionOptions) -> Any:
        opened.append((path, options))
        return _FakeSession()

    SileroVad.load(silero, factory=factory)

    [(path, options)] = opened
    assert path == str(silero.path(SILERO_FILE))
    assert options.intra_op_num_threads == 1
    assert options.inter_op_num_threads == 1


def test_load_refuses_a_model_that_is_not_silero(tmp_path: Path) -> None:
    other = verified_stand_in(tmp_path, {SILERO_FILE: ONNX_BYTES}, "something-else")

    with pytest.raises(SpeechEngineError, match=SILERO_MODEL_ID):
        SileroVad.load(other, factory=lambda *_: _FakeSession())


def test_a_load_failure_is_reported_by_type_without_its_message(silero: Any) -> None:
    def factory(*_: object) -> Any:
        raise RuntimeError("/home/someone/secret/path is corrupt")

    with pytest.raises(SpeechEngineError) as caught:
        SileroVad.load(silero, factory=factory)

    assert "RuntimeError" in str(caught.value)
    assert "secret" not in str(caught.value)


def test_load_refuses_a_model_with_other_inputs(silero: Any) -> None:
    with pytest.raises(SpeechEngineError, match="unexpected inputs"):
        SileroVad.load(silero, factory=lambda *_: _FakeSession(inputs=("input", "h", "c", "sr")))


def test_a_frame_is_scaled_and_follows_the_previous_frames_context() -> None:
    session = _FakeSession()
    vad = _vad(session)

    vad.probability(_frame(16384, -32768))
    vad.probability(_frame(*range(FRAME_SAMPLES)))

    first, second = session.feeds
    assert first["input"].shape == (1, CONTEXT_SAMPLES + FRAME_SAMPLES)
    assert np.all(first["input"][0, :CONTEXT_SAMPLES] == 0.0)
    assert first["input"][0, CONTEXT_SAMPLES : CONTEXT_SAMPLES + 2].tolist() == [0.5, -1.0]
    assert np.array_equal(
        second["input"][0, :CONTEXT_SAMPLES], first["input"][0, -CONTEXT_SAMPLES:]
    )
    assert int(first["sr"]) == SAMPLE_RATE
    assert first["sr"].dtype == np.int64


def test_the_recurrent_state_is_carried_between_frames_and_cleared_by_reset() -> None:
    session = _FakeSession()
    vad = _vad(session)

    vad.probability(_frame())
    vad.probability(_frame())
    vad.reset()
    vad.probability(_frame(1))

    states = [feed["state"] for feed in session.feeds]
    assert all(state.shape == STATE_SHAPE for state in states)
    assert [float(state.flat[0]) for state in states] == [0.0, 1.0, 0.0]
    assert np.all(session.feeds[2]["input"][0, :CONTEXT_SAMPLES] == 0.0)


def test_the_probability_is_returned() -> None:
    assert _vad(_FakeSession(probability=0.75)).probability(_frame()) == pytest.approx(0.75)


@pytest.mark.parametrize("size", [0, FRAME_BYTES - 2, FRAME_BYTES + 2, FRAME_BYTES - 1])
def test_a_frame_of_the_wrong_size_is_refused(size: int) -> None:
    with pytest.raises(SpeechEngineError, match="512 samples"):
        _vad(_FakeSession()).probability(b"\x00" * size)


@pytest.mark.parametrize("probability", [math.nan, -0.5, 1.5])
def test_a_model_output_that_is_not_a_probability_is_refused(probability: float) -> None:
    with pytest.raises(SpeechEngineError, match="invalid probability"):
        _vad(_FakeSession(probability=probability)).probability(_frame())


@pytest.mark.real_models
async def test_the_real_model_hears_speech_and_not_silence() -> None:
    silero = await asyncio.to_thread(downloaded_model, SILERO_MODEL_ID)
    voice = await asyncio.to_thread(downloaded_model, PIPER_VOICE_MODEL_ID)
    if silero is None or voice is None:
        pytest.skip(
            "run `orvane models download silero-vad-v6 piper-en-us-ljspeech-medium`"
            " with ORVANE_DATA set"
        )
    worker = SpeechWorker(worker_command(voice))
    try:
        speech = await worker.synthesize("Open the quarterly report and read me the summary.")
    finally:
        await worker.aclose()
    vad = await asyncio.to_thread(SileroVad.load, silero)

    quiet = [vad.probability(b"\x00" * FRAME_BYTES) for _ in range(30)]
    vad.reset()
    whole = len(speech) // FRAME_BYTES * FRAME_BYTES
    spoken = [
        vad.probability(speech[start : start + FRAME_BYTES])
        for start in range(0, whole, FRAME_BYTES)
    ]

    assert max(quiet) < 0.1
    assert sum(p >= 0.5 for p in spoken) >= len(spoken) // 2
