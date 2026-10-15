"""Speech to text: wire PCM to samples, one decode at a time, errors that quote nothing."""

from __future__ import annotations

import asyncio
import os
import struct
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

import pytest
from fakes.model_files import ONNX_BYTES, TEXT_BYTES, manifest_of, pin, write_model

from orvane.models.errors import ModelSupplyError
from orvane.models.manifest import load_manifest
from orvane.models.store import MODELS_DIRNAME, ModelStore, VerifiedModel
from orvane.voice.errors import SpeechEngineError
from orvane.voice.speech_to_text import (
    MOONSHINE_MODEL_ID,
    MoonshineRecognizer,
    OfflineSpeechToText,
)

_TIMEOUT_S = 5.0
_MOONSHINE_FILES = {
    "preprocess.onnx": ONNX_BYTES,
    "encode.int8.onnx": ONNX_BYTES,
    "uncached_decode.int8.onnx": ONNX_BYTES,
    "cached_decode.int8.onnx": ONNX_BYTES,
    "tokens.txt": TEXT_BYTES,
}


def _pcm(*samples: int) -> bytes:
    return struct.pack(f"<{len(samples)}h", *samples)


class _Recognizer:
    """Returns a fixed text and records what it was given."""

    def __init__(self, text: str = "hello") -> None:
        self.text = text
        self.calls: list[tuple[list[float], int]] = []
        self.error: Exception | None = None

    def recognize(self, samples: Sequence[float], sample_rate: int) -> str:
        self.calls.append((list(samples), sample_rate))
        if self.error is not None:
            raise self.error
        return self.text


async def test_wire_pcm_is_decoded_as_full_scale_samples_at_16_khz() -> None:
    recognizer = _Recognizer()

    await OfflineSpeechToText(recognizer).transcribe(_pcm(0, 16384, -32768, 32767))

    assert recognizer.calls == [([0.0, 0.5, -1.0, 32767 / 32768], 16_000)]


async def test_the_transcript_is_trimmed_to_single_spaces() -> None:
    stt = OfflineSpeechToText(_Recognizer("  turn the\n volume   up  "))

    assert await stt.transcribe(_pcm(1, 2)) == "turn the volume up"


async def test_audio_that_is_not_whole_samples_is_refused_before_decoding() -> None:
    recognizer = _Recognizer()

    with pytest.raises(SpeechEngineError):
        await OfflineSpeechToText(recognizer).transcribe(b"\x01\x02\x03")

    assert recognizer.calls == []


@pytest.mark.parametrize("error", [RuntimeError("/home/u/models/x.onnx: bad"), ValueError("x")])
async def test_an_engine_failure_is_reported_without_its_message(error: Exception) -> None:
    recognizer = _Recognizer()
    recognizer.error = error

    with pytest.raises(SpeechEngineError) as caught:
        await OfflineSpeechToText(recognizer).transcribe(_pcm(1))

    assert "/home/u" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


async def test_the_wire_byte_order_is_honoured_on_big_endian_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recognizer = _Recognizer()
    monkeypatch.setattr(sys, "byteorder", "big")

    await OfflineSpeechToText(recognizer).transcribe(_pcm(0x0100))

    assert recognizer.calls[0][0] == [0x0001 / 32768]


class _BlockingRecognizer:
    """Holds every decode until released, and records how many ran at once."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.entered = threading.Semaphore(0)
        self._lock = threading.Lock()
        self.running = 0
        self.most = 0

    def recognize(self, samples: Sequence[float], sample_rate: int) -> str:
        with self._lock:
            self.running += 1
            self.most = max(self.most, self.running)
        self.entered.release()
        self.release.wait(_TIMEOUT_S)
        with self._lock:
            self.running -= 1
        return "done"


async def test_turns_are_decoded_one_at_a_time() -> None:
    recognizer = _BlockingRecognizer()
    stt = OfflineSpeechToText(recognizer)

    first = asyncio.create_task(stt.transcribe(_pcm(1)))
    second = asyncio.create_task(stt.transcribe(_pcm(2)))
    await asyncio.to_thread(recognizer.entered.acquire, timeout=_TIMEOUT_S)
    recognizer.release.set()

    assert await asyncio.wait_for(asyncio.gather(first, second), _TIMEOUT_S) == ["done", "done"]
    assert recognizer.most == 1


# Loading Moonshine


@pytest.fixture
def moonshine(tmp_path: Path) -> VerifiedModel:
    """A verified model laid out like Moonshine, with stand-in bytes."""
    root = tmp_path / "models"
    root.mkdir(mode=0o700)
    write_model(root, _MOONSHINE_FILES, model_id=MOONSHINE_MODEL_ID)
    pins = (pin(name, data) for name, data in _MOONSHINE_FILES.items())
    return ModelStore(root, manifest_of(*pins, model_id=MOONSHINE_MODEL_ID)).verify(
        MOONSHINE_MODEL_ID
    )


class _FakeOfflineStream:
    def __init__(self) -> None:
        self.received: tuple[int, list[float]] | None = None
        self.result = type("Result", (), {"text": "lamps light up"})()

    def accept_waveform(self, sample_rate: int, waveform: Sequence[float]) -> None:
        self.received = (sample_rate, list(waveform))


class _FakeOfflineRecognizer:
    def __init__(self) -> None:
        self.streams: list[_FakeOfflineStream] = []
        self.decoded: list[_FakeOfflineStream] = []

    def create_stream(self) -> _FakeOfflineStream:
        self.streams.append(_FakeOfflineStream())
        return self.streams[-1]

    def decode_stream(self, s: _FakeOfflineStream) -> None:
        self.decoded.append(s)


def test_moonshine_is_loaded_from_the_verified_files(moonshine: VerifiedModel) -> None:
    received: dict[str, object] = {}
    runtime = _FakeOfflineRecognizer()

    def factory(**kwargs: object) -> _FakeOfflineRecognizer:
        received.update(kwargs)
        return runtime

    recognizer = MoonshineRecognizer.load(moonshine, threads=3, factory=factory)

    assert received == {
        "preprocessor": str(moonshine.path("preprocess.onnx")),
        "encoder": str(moonshine.path("encode.int8.onnx")),
        "uncached_decoder": str(moonshine.path("uncached_decode.int8.onnx")),
        "cached_decoder": str(moonshine.path("cached_decode.int8.onnx")),
        "tokens": str(moonshine.path("tokens.txt")),
        "num_threads": 3,
    }
    assert recognizer.recognize([0.25], 16_000) == "lamps light up"
    assert runtime.streams[0].received == (16_000, [0.25])
    assert runtime.decoded == runtime.streams


def test_a_runtime_that_refuses_the_model_is_reported_without_paths(
    moonshine: VerifiedModel,
) -> None:
    def factory(**_kwargs: object) -> _FakeOfflineRecognizer:
        raise RuntimeError(f"Load model from {moonshine.directory} failed")

    with pytest.raises(SpeechEngineError) as caught:
        MoonshineRecognizer.load(moonshine, factory=factory)

    assert str(moonshine.directory) not in str(caught.value)
    assert caught.value.__cause__ is None


def test_only_the_moonshine_model_is_accepted(tmp_path: Path) -> None:
    root = tmp_path / "models"
    root.mkdir(mode=0o700)
    write_model(root, {"a.onnx": ONNX_BYTES}, model_id="other")
    other = ModelStore(root, manifest_of(pin("a.onnx", ONNX_BYTES), model_id="other")).verify(
        "other"
    )

    with pytest.raises(SpeechEngineError):
        MoonshineRecognizer.load(other, factory=lambda **_: _FakeOfflineRecognizer())


# The real model, when downloaded


def _downloaded_moonshine() -> VerifiedModel | None:
    data = os.environ.get("ORVANE_DATA")
    if data is None:
        return None
    manifest = load_manifest(Path(__file__).resolve().parents[3] / "config/model-manifest.yaml")
    store = ModelStore(Path(data) / MODELS_DIRNAME, manifest)
    try:
        return store.verify(MOONSHINE_MODEL_ID)
    except ModelSupplyError:
        return None


@pytest.mark.real_models
async def test_the_real_model_hears_nothing_in_silence() -> None:
    model = await asyncio.to_thread(_downloaded_moonshine)
    if model is None:
        pytest.skip("run `orvane models download moonshine-base-en-int8` with ORVANE_DATA set")
    recognizer = await asyncio.to_thread(MoonshineRecognizer.load, model)

    assert await OfflineSpeechToText(recognizer).transcribe(bytes(32_000)) == ""
