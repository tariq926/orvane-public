"""Speech to text: wire PCM to samples, one decode at a time, errors that quote nothing."""

from __future__ import annotations

import asyncio
import json
import logging
import math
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
    WHISPER_TURBO_MODEL_ID,
    MoonshineRecognizer,
    OfflineSpeechToText,
    WhisperRecognizer,
    _clean_transcript,
    clipped_fraction,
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


def _tone(hz: float, peak: float, seconds: float = 1.0) -> bytes:
    """A sine wave at `hz` with amplitude `peak` (full scale is 1.0), as wire PCM."""
    count = int(16_000 * seconds)
    step = 2 * math.pi * hz / 16_000
    return _pcm(*(round(peak * 32767 * math.sin(step * n)) for n in range(count)))


def _samples(pcm: bytes) -> tuple[int, ...]:
    return struct.unpack(f"<{len(pcm) // 2}h", pcm)


def _rms(samples: Sequence[float]) -> float:
    return math.sqrt(sum(sample * sample for sample in samples) / len(samples))


def _peak(samples: Sequence[float]) -> float:
    return max(abs(sample) for sample in samples)


async def test_wire_pcm_is_decoded_at_16_khz_and_short_turns_are_padded() -> None:
    recognizer = _Recognizer()

    await OfflineSpeechToText(recognizer).transcribe(_tone(1_000, 0.8, seconds=0.1))

    samples, rate = recognizer.calls[0]
    assert rate == 16_000
    assert _peak(samples[:1_600]) == pytest.approx(0.8, abs=0.02)
    assert len(samples) >= 16_000 // 4  # short turns are padded for the encoder


def test_quiet_speech_is_boosted_and_loud_speech_is_left_alone() -> None:
    assert _peak(prepare_waveform(_tone(1_000, 0.2))) == pytest.approx(0.9, abs=0.02)
    assert _peak(prepare_waveform(_tone(1_000, 0.8))) == pytest.approx(0.8, abs=0.02)


def test_the_boost_is_capped_so_near_silence_is_not_amplified_into_noise() -> None:
    # A peak of 0.003 would need 300x to reach 0.9; Whisper hears words in noise boosted that far.
    boosted = prepare_waveform(_tone(1_000, 0.003))

    assert _peak(boosted) == pytest.approx(0.003 * 8, rel=0.05)


def test_low_rumble_is_removed_and_speech_frequencies_pass() -> None:
    rumble = prepare_waveform(_tone(30, 0.5))
    voice = prepare_waveform(_tone(1_000, 0.5))

    assert _rms(rumble) < 0.01 * _rms(voice)
    assert _rms(voice) == pytest.approx(0.5 / math.sqrt(2), rel=0.02)


def test_a_rumble_does_not_hide_quiet_speech_from_the_boost() -> None:
    # Loud fan rumble sets the raw peak; once removed, the quiet voice under it is boosted.
    rumble, voice = _samples(_tone(40, 0.5)), _samples(_tone(1_000, 0.15))
    mixed = _pcm(*(a + b for a, b in zip(rumble, voice, strict=True)))

    assert _peak(prepare_waveform(mixed)) == pytest.approx(0.9, abs=0.05)


def test_clipping_is_measured_as_the_share_of_samples_at_full_scale() -> None:
    assert clipped_fraction(b"") == 0.0
    assert clipped_fraction(_pcm(0, 1_000, -1_000, 5)) == 0.0
    assert clipped_fraction(_pcm(32767, -32768, 0, 100)) == 0.5


async def test_a_clipped_turn_is_still_decoded_and_warns_without_audio(
    caplog: pytest.LogCaptureFixture,
) -> None:
    recognizer = _Recognizer()

    with caplog.at_level(logging.WARNING, logger="orvane.voice.speech_to_text"):
        await OfflineSpeechToText(recognizer).transcribe(_pcm(32767, -32768, 0, 0))

    assert len(recognizer.calls) == 1
    events = [json.loads(record.getMessage()) for record in caplog.records]
    assert events == [{"event": "voice.input_clipped", "percent": 50.0}]


async def test_a_clean_turn_does_not_warn(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="orvane.voice.speech_to_text"):
        await OfflineSpeechToText(_Recognizer()).transcribe(_tone(1_000, 0.5, seconds=0.1))

    assert caplog.records == []


@pytest.mark.parametrize("raw", ["[BLANK_AUDIO]", "[BLANK_AUDIO", " blank_audio "])
def test_whisper_blank_audio_placeholder_is_empty(raw: str) -> None:
    assert _clean_transcript(raw) == ""


@pytest.mark.parametrize(
    "raw",
    [
        " Thank you.",
        "you",
        " Thanks for watching!",
        "Thank you. Thank you.",
        "[Music]",
        "(upbeat music)",
        "*sigh*",
        " [ Silence ] ",
        "...",
    ],
)
def test_what_whisper_invents_for_noise_is_dropped(raw: str) -> None:
    assert _clean_transcript(raw) == ""


@pytest.mark.parametrize(
    "raw",
    [
        "Thank you, turn the volume up.",
        "You can close Firefox.",
        "Open YouTube",
        "undo that",
    ],
)
def test_requests_that_contain_those_words_are_kept(raw: str) -> None:
    assert _clean_transcript(raw) == raw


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


_TURBO_FILES = {
    "turbo-encoder.int8.onnx": ONNX_BYTES,
    "turbo-decoder.int8.onnx": ONNX_BYTES,
    "turbo-tokens.txt": TEXT_BYTES,
}


def test_whisper_turbo_is_loaded_from_its_own_files_in_english(tmp_path: Path) -> None:
    turbo = verified_stand_in(tmp_path, _TURBO_FILES, WHISPER_TURBO_MODEL_ID)
    received: dict[str, object] = {}

    def factory(**kwargs: object) -> _FakeOfflineRecognizer:
        received.update(kwargs)
        return _FakeOfflineRecognizer()

    WhisperRecognizer.load(turbo, factory=factory)

    assert received == {
        "encoder": str(turbo.path("turbo-encoder.int8.onnx")),
        "decoder": str(turbo.path("turbo-decoder.int8.onnx")),
        "tokens": str(turbo.path("turbo-tokens.txt")),
        # Turbo is multilingual; English is forced so it never transcribes into another language.
        "language": "en",
        "task": "transcribe",
        "num_threads": 4,
    }


def test_each_whisper_decodes_with_its_own_thread_count_by_default(
    tmp_path: Path, whisper: VerifiedModel
) -> None:
    turbo = verified_stand_in(tmp_path, _TURBO_FILES, WHISPER_TURBO_MODEL_ID)
    threads: list[object] = []

    def factory(**kwargs: object) -> _FakeOfflineRecognizer:
        threads.append(kwargs["num_threads"])
        return _FakeOfflineRecognizer()

    WhisperRecognizer.load(whisper, factory=factory)
    WhisperRecognizer.load(turbo, factory=factory)

    assert threads == [2, 4]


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
