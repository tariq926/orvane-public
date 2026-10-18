"""The Piper worker process: handshake, framing, timeouts, limits, restarts and shutdown.

Each test runs a real subprocess (`tests/fakes/tts_worker.py`) so pipes, exits and kills are
the operating system's, not a mock's.
"""

from __future__ import annotations

import asyncio
import logging
import struct
import sys
from pathlib import Path
from typing import Any

import pytest
from fakes.model_files import ONNX_BYTES, TEXT_BYTES, downloaded_model, verified_stand_in
from fakes.tts_worker import SAMPLE_VALUE

from orvane.voice.errors import SpeechEngineError
from orvane.voice.speech_to_text import (
    MOONSHINE_MODEL_ID,
    MoonshineRecognizer,
    OfflineSpeechToText,
)
from orvane.voice.text_to_speech import (
    KOKORO_SPEAKER_ID,
    KOKORO_VOICE_MODEL_ID,
    PIPER_CONFIG_FILE,
    PIPER_VOICE_FILE,
    PIPER_VOICE_MODEL_ID,
    SpeechWorker,
    worker_command,
)
from orvane.voice.tts_pipe import MAX_SENTENCE_BYTES

_FAKE_WORKER = Path(__file__).resolve().parents[2] / "fakes" / "tts_worker.py"
_QUICK_S = 0.5
_PRIVATE = "my bank PIN is 4921"


class _Spawner:
    """Starts real processes and remembers them, so tests can see restarts and kills."""

    def __init__(self) -> None:
        self.processes: list[asyncio.subprocess.Process] = []

    async def __call__(self, *args: str, **kwargs: Any) -> asyncio.subprocess.Process:
        process = await asyncio.create_subprocess_exec(*args, **kwargs)
        self.processes.append(process)
        return process

    @property
    def all_exited(self) -> bool:
        return all(process.returncode is not None for process in self.processes)


def _worker(mode: str, spawner: _Spawner, *extra: str, **timeouts: float) -> SpeechWorker:
    command = (sys.executable, str(_FAKE_WORKER), mode, *extra)
    return SpeechWorker(command, spawn=spawner, **timeouts)


def _spoken(text: str) -> bytes:
    return struct.pack("<h", SAMPLE_VALUE) * len(text)


@pytest.fixture
def spawner() -> _Spawner:
    return _Spawner()


# The command line


def test_the_worker_is_run_on_the_verified_voice_files(tmp_path: Path) -> None:
    files = {PIPER_VOICE_FILE: ONNX_BYTES, PIPER_CONFIG_FILE: TEXT_BYTES}
    voice = verified_stand_in(tmp_path, files, PIPER_VOICE_MODEL_ID)

    command = worker_command(voice, python="/usr/bin/python3")

    assert command == (
        "/usr/bin/python3",
        "-m",
        "orvane_tts_piper",
        "--model",
        str(voice.path(PIPER_VOICE_FILE)),
        "--config",
        str(voice.path(PIPER_CONFIG_FILE)),
    )


_KOKORO_FILES = {
    "model.onnx": ONNX_BYTES,
    "voices.bin": b"\x00\x00\x80\x3f" * 8,
    "tokens.txt": TEXT_BYTES,
    "lexicon-us-en.txt": TEXT_BYTES,
    "espeak-ng-data/phontab": b"\x80\x00\x00\x00" * 4,
    "espeak-ng-data/en_dict": b"\x00\x04\x00\x00" * 4,
}


def test_the_kokoro_worker_is_run_on_the_verified_files_as_am_michael(tmp_path: Path) -> None:
    voice = verified_stand_in(tmp_path, _KOKORO_FILES, KOKORO_VOICE_MODEL_ID)

    command = worker_command(voice, python="/usr/bin/python3")

    assert command == (
        "/usr/bin/python3",
        "-m",
        "orvane_tts_kokoro",
        "--model",
        str(voice.path("model.onnx")),
        "--voices",
        str(voice.path("voices.bin")),
        "--tokens",
        str(voice.path("tokens.txt")),
        "--lexicon",
        str(voice.path("lexicon-us-en.txt")),
        # The folder holding the verified phoneme tables, never a path from elsewhere.
        "--data-dir",
        str(voice.path("espeak-ng-data/phontab").parent),
        "--speaker",
        "16",
        "--threads",
        "4",
    )


def test_only_a_known_voice_is_accepted(tmp_path: Path) -> None:
    other = verified_stand_in(tmp_path, {"a.onnx": ONNX_BYTES}, "other")

    with pytest.raises(SpeechEngineError):
        worker_command(other)


@pytest.mark.parametrize("command", [(), ("python3", "-m", "orvane_tts_piper")])
def test_the_worker_must_be_an_absolute_executable(command: tuple[str, ...]) -> None:
    with pytest.raises(SpeechEngineError):
        SpeechWorker(command)


# Speaking


async def test_a_sentence_comes_back_as_wire_audio(spawner: _Spawner) -> None:
    worker = _worker("ok", spawner)

    try:
        assert await worker.synthesize("Hello there.") == _spoken("Hello there.")
        assert await worker.synthesize("") == b""
    finally:
        await worker.aclose()


async def test_one_worker_serves_every_sentence(spawner: _Spawner) -> None:
    worker = _worker("ok", spawner)

    try:
        await worker.start()
        await worker.start()
        await worker.synthesize("one")
        await worker.synthesize("two")
    finally:
        await worker.aclose()

    assert len(spawner.processes) == 1


async def test_concurrent_sentences_take_turns(spawner: _Spawner) -> None:
    worker = _worker("ok", spawner)
    sentences = ["a", "bb", "ccc", "dddd"]

    try:
        spoken = await asyncio.gather(*(worker.synthesize(text) for text in sentences))
    finally:
        await worker.aclose()

    assert spoken == [_spoken(text) for text in sentences]


async def test_a_refused_sentence_fails_but_keeps_the_worker(spawner: _Spawner) -> None:
    worker = _worker("ok", spawner)

    try:
        with pytest.raises(SpeechEngineError):
            await worker.synthesize("fail")
        assert await worker.synthesize("next") == _spoken("next")
    finally:
        await worker.aclose()

    assert len(spawner.processes) == 1


async def test_an_overlong_sentence_is_refused_without_a_worker(spawner: _Spawner) -> None:
    worker = _worker("ok", spawner)

    with pytest.raises(SpeechEngineError):
        await worker.synthesize("a" * (MAX_SENTENCE_BYTES + 1))

    assert spawner.processes == []


# A worker that never becomes ready


@pytest.mark.parametrize("mode", ["silent", "exit", "wrong-first", "garbage"])
async def test_a_worker_that_does_not_report_ready_is_killed(
    mode: str, spawner: _Spawner, caplog: pytest.LogCaptureFixture
) -> None:
    worker = _worker(mode, spawner, start_timeout_s=_QUICK_S)

    with caplog.at_level(logging.WARNING), pytest.raises(SpeechEngineError):
        await worker.start()

    assert spawner.all_exited
    assert "voice.tts_unavailable" in caplog.text


async def test_a_missing_worker_program_is_reported(tmp_path: Path) -> None:
    worker = SpeechWorker((str(tmp_path / "no-such-python"), "-m", "orvane_tts_piper"))

    with pytest.raises(SpeechEngineError):
        await worker.start()


# A worker that misbehaves mid-sentence


@pytest.mark.parametrize("mode", ["crash", "hang", "unexpected", "oversize"])
async def test_a_misbehaving_worker_is_killed(mode: str, spawner: _Spawner) -> None:
    worker = _worker(mode, spawner, sentence_timeout_s=_QUICK_S)

    with pytest.raises(SpeechEngineError):
        await worker.synthesize("Hello.")

    assert spawner.all_exited


async def test_the_next_sentence_after_a_crash_starts_a_new_worker(
    spawner: _Spawner, tmp_path: Path
) -> None:
    worker = _worker("crash-once", spawner, str(tmp_path / "crashed"))

    try:
        with pytest.raises(SpeechEngineError):
            await worker.synthesize("first")
        assert await worker.synthesize("second") == _spoken("second")
    finally:
        await worker.aclose()

    assert len(spawner.processes) == 2


async def test_a_cancelled_sentence_kills_the_worker(spawner: _Spawner) -> None:
    worker = _worker("hang", spawner)
    await worker.start()
    speaking = asyncio.create_task(worker.synthesize("Hello."))
    await asyncio.sleep(0.2)

    speaking.cancel()

    with pytest.raises(asyncio.CancelledError):
        await speaking
    assert spawner.all_exited


async def test_cancelling_a_start_kills_the_worker(spawner: _Spawner) -> None:
    worker = _worker("silent", spawner)
    starting = asyncio.create_task(worker.start())
    await asyncio.sleep(0.2)

    starting.cancel()

    with pytest.raises(asyncio.CancelledError):
        await starting
    assert spawner.processes
    assert spawner.all_exited


async def test_failures_never_quote_the_sentence(
    spawner: _Spawner, caplog: pytest.LogCaptureFixture
) -> None:
    worker = _worker("crash", spawner)

    with caplog.at_level(logging.DEBUG), pytest.raises(SpeechEngineError) as raised:
        await worker.synthesize(_PRIVATE)

    assert _PRIVATE not in str(raised.value)
    assert _PRIVATE not in caplog.text


# Shutdown


async def test_closing_lets_the_worker_exit_cleanly(spawner: _Spawner) -> None:
    worker = _worker("ok", spawner)
    await worker.start()

    await worker.aclose()
    await worker.aclose()

    assert [process.returncode for process in spawner.processes] == [0]


async def test_closing_kills_a_worker_that_lingers(spawner: _Spawner) -> None:
    worker = _worker("stubborn", spawner, stop_timeout_s=0.2)
    await worker.start()

    await worker.aclose()

    assert spawner.all_exited
    assert spawner.processes[0].returncode != 0


async def test_closing_an_unstarted_worker_does_nothing(spawner: _Spawner) -> None:
    await _worker("ok", spawner).aclose()

    assert spawner.processes == []


# The real voice, when downloaded


@pytest.mark.real_models
@pytest.mark.parametrize("voice_id", [KOKORO_VOICE_MODEL_ID, PIPER_VOICE_MODEL_ID])
async def test_the_real_voice_is_understood_by_the_real_recognizer(voice_id: str) -> None:
    voice = await asyncio.to_thread(downloaded_model, voice_id)
    ears = await asyncio.to_thread(downloaded_model, MOONSHINE_MODEL_ID)
    if voice is None or ears is None:
        pytest.skip(
            f"run `orvane models download {voice_id} moonshine-base-en-int8` with ORVANE_DATA set"
        )
    worker = SpeechWorker(worker_command(voice))
    try:
        speech = await worker.synthesize("Moved the report to your documents folder.")
    finally:
        await worker.aclose()
    recognizer = await asyncio.to_thread(MoonshineRecognizer.load, ears)

    heard = await OfflineSpeechToText(recognizer).transcribe(speech)

    assert "report" in heard.lower()
    assert "documents" in heard.lower()


@pytest.mark.real_models
async def test_the_kokoro_speaker_is_am_michael() -> None:
    voice = await asyncio.to_thread(downloaded_model, KOKORO_VOICE_MODEL_ID)
    if voice is None:
        pytest.skip(f"run `orvane models download {KOKORO_VOICE_MODEL_ID}` with ORVANE_DATA set")
    # Imported here: only this real-model test reads the model's metadata.
    import onnxruntime

    session = await asyncio.to_thread(
        onnxruntime.InferenceSession,
        str(voice.path("model.onnx")),
        providers=["CPUExecutionProvider"],
    )
    names = session.get_modelmeta().custom_metadata_map["speaker_names"].split(",")

    assert names[KOKORO_SPEAKER_ID] == "am_michael"
