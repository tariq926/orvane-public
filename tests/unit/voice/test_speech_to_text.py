"""Speech to text: wire PCM to samples, one decode at a time, errors that quote nothing."""

from __future__ import annotations

import asyncio
import struct
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

import pytest
from fakes.model_files import (
    ONNX_BYTES,
    TEXT_BYTES,
    downloaded_model,
    verified_stand_in,
)

from orvane.models.store import VerifiedModel
from orvane.voice.errors import SpeechEngineError
from orvane.voice.speech_to_text import (
    MOONSHINE_MODEL_ID,
    WHISPER_MODEL_ID,
    MoonshineRecognizer,
    OfflineSpeechToText,
    WhisperRecognizer,
    _clean_transcript,
    prepare_waveform,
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

    samples, rate = recognizer.calls[0]
    assert rate == 16_000
    assert samples[:4] == [0.0, 0.5, -1.0, 32767 / 32768]
    assert len(samples) >= 16_000 // 4  # short turns are padded for the encoder


def test_quiet_peaks_are_boosted_and_loud_peaks_are_left_alone() -> None:
    quiet = prepare_waveform(_pcm(100, -100, 50))
    assert max(abs(sample) for sample in quiet) == pytest.approx(0.9)
    loud = prepare_waveform(_pcm(0, 16384, -32768, 32767))
    assert loud[:4] == [0.0, 0.5, -1.0, 32767 / 32768]


@pytest.mark.parametrize("raw", ["[BLANK_AUDIO]", "[BLANK_AUDIO", " blank_audio "])
def test_whisper_blank_audio_placeholder_is_empty(raw: str) -> None:
    assert _clean_transcript(raw) == ""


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


def test_the_wire_byte_order_is_honoured_on_big_endian_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from orvane.voice.speech_to_text import pcm_to_floats

    monkeypatch.setattr(sys, "byteorder", "big")
    # Little-endian wire bytes 00 01 become sample 0x0001 after byteswap on a big-endian host.
    assert pcm_to_floats(_pcm(0x0100)) == [0x0001 / 32768]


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
    return verified_stand_in(tmp_path, _MOONSHINE_FILES, MOONSHINE_MODEL_ID)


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
    other = verified_stand_in(tmp_path, {"a.onnx": ONNX_BYTES}, "other")

    with pytest.raises(SpeechEngineError):
        MoonshineRecognizer.load(other, factory=lambda **_: _FakeOfflineRecognizer())


_WHISPER_FILES = {
    "small.en-encoder.int8.onnx": ONNX_BYTES,
    "small.en-decoder.int8.onnx": ONNX_BYTES,
    "small.en-tokens.txt": TEXT_BYTES,
}


@pytest.fixture
def whisper(tmp_path: Path) -> VerifiedModel:
    """A verified model laid out like Whisper small.en, with stand-in bytes."""
    return verified_stand_in(tmp_path, _WHISPER_FILES, WHISPER_MODEL_ID)


def test_whisper_is_loaded_from_the_verified_files(whisper: VerifiedModel) -> None:
    received: dict[str, object] = {}
    runtime = _FakeOfflineRecognizer()

    def factory(**kwargs: object) -> _FakeOfflineRecognizer:
        received.update(kwargs)
        return runtime

    recognizer = WhisperRecognizer.load(whisper, threads=2, factory=factory)

    assert received == {
        "encoder": str(whisper.path("small.en-encoder.int8.onnx")),
        "decoder": str(whisper.path("small.en-decoder.int8.onnx")),
        "tokens": str(whisper.path("small.en-tokens.txt")),
        "language": "en",
        "task": "transcribe",
        "num_threads": 2,
    }
    assert recognizer.recognize([0.1], 16_000) == "lamps light up"


def test_only_the_whisper_model_is_accepted(tmp_path: Path) -> None:
    other = verified_stand_in(tmp_path, {"a.onnx": ONNX_BYTES}, "other")

    with pytest.raises(SpeechEngineError):
        WhisperRecognizer.load(other, factory=lambda **_: _FakeOfflineRecognizer())


# The real model, when downloaded


@pytest.mark.real_models
async def test_the_real_model_hears_nothing_in_silence() -> None:
    model = await asyncio.to_thread(downloaded_model, WHISPER_MODEL_ID)
    if model is None:
        model = await asyncio.to_thread(downloaded_model, MOONSHINE_MODEL_ID)
        if model is None:
            pytest.skip(
                "run `orvane models download whisper-small-en-int8` (or moonshine-base-en-int8)"
            )
        recognizer = await asyncio.to_thread(MoonshineRecognizer.load, model)
    else:
        recognizer = await asyncio.to_thread(WhisperRecognizer.load, model)

    assert await OfflineSpeechToText(recognizer).transcribe(bytes(32_000)) == ""
