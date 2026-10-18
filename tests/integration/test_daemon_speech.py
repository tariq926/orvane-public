"""The daemon opens speech engines only from verified models, and runs without them otherwise."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import Path

import pytest
from fakes import FakeMonotonicClock
from fakes.daemon import OpenDaemon
from fakes.model_files import (
    ONNX_BYTES,
    TEXT_BYTES,
    manifest_of,
    pin,
    verified_stand_in,
    write_model,
)

from orvane.models.manifest import MANIFEST_FILENAME, ModelManifest
from orvane.models.store import MODELS_DIRNAME, VerifiedModel
from orvane.voice.errors import SpeechEngineError
from orvane.voice.speech_to_text import (
    MOONSHINE_MODEL_ID,
    WHISPER_MODEL_ID,
    WHISPER_TURBO_MODEL_ID,
    OfflineSpeechToText,
)
from orvane.voice.text_to_speech import KOKORO_VOICE_MODEL_ID, PIPER_VOICE_MODEL_ID, SpeechWorker
from orvane.voice.transport import SOCKET_NAME, VOICE_DIRECTORY_NAME
from orvane_daemon.speech import (
    SpeechLoaders,
    Synthesizer,
    open_speech_engines,
    serve_voice,
)

_MODELS = {
    MOONSHINE_MODEL_ID: {
        "preprocess.onnx": ONNX_BYTES,
        "encode.int8.onnx": ONNX_BYTES,
        "uncached_decode.int8.onnx": ONNX_BYTES,
        "cached_decode.int8.onnx": ONNX_BYTES,
        "tokens.txt": TEXT_BYTES,
    },
    PIPER_VOICE_MODEL_ID: {
        "en_US-ljspeech-medium.onnx": ONNX_BYTES,
        "en_US-ljspeech-medium.onnx.json": TEXT_BYTES,
    },
}


_WHISPERS = {
    WHISPER_TURBO_MODEL_ID: {
        "turbo-encoder.int8.onnx": ONNX_BYTES,
        "turbo-decoder.int8.onnx": ONNX_BYTES,
        "turbo-tokens.txt": TEXT_BYTES,
    },
    WHISPER_MODEL_ID: {
        "small.en-encoder.int8.onnx": ONNX_BYTES,
        "small.en-decoder.int8.onnx": ONNX_BYTES,
        "small.en-tokens.txt": TEXT_BYTES,
    },
}


class _Recognizer:
    def recognize(self, samples: Sequence[float], sample_rate: int) -> str:
        return "heard"


class _Synthesizer:
    def __init__(self, *, fail_to_start: bool = False, hang_on_start: bool = False) -> None:
        self.fail_to_start = fail_to_start
        self.hang_on_start = hang_on_start
        self.starting = asyncio.Event()
        self.started = False
        self.closed = False

    async def start(self) -> None:
        self.starting.set()
        if self.fail_to_start:
            raise SpeechEngineError("the worker failed to start")
        if self.hang_on_start:
            await asyncio.Event().wait()
        self.started = True

    async def synthesize(self, sentence: str) -> bytes:
        return b"\x00\x00"

    async def aclose(self) -> None:
        self.closed = True


class _Loaders:
    """Records which verified models were turned into engines."""

    def __init__(self, synthesizer: _Synthesizer, *, recognizer_fails: bool = False) -> None:
        self.synthesizer = synthesizer
        self.recognizer_fails = recognizer_fails
        self.loaded: list[str] = []

    def recognizer(self, model: VerifiedModel) -> _Recognizer:
        self.loaded.append(model.entry.id)
        if self.recognizer_fails:
            raise SpeechEngineError("the model would not load")
        return _Recognizer()

    def synthesize_with(self, model: VerifiedModel) -> Synthesizer:
        self.loaded.append(model.entry.id)
        return self.synthesizer

    def as_loaders(self) -> SpeechLoaders:
        return SpeechLoaders(
            whisper=self.recognizer,
            moonshine=self.recognizer,
            synthesizer=self.synthesize_with,
        )


def _install(
    tmp_path: Path,
    *,
    model_ids: Sequence[str] = tuple(_MODELS),
    catalog: Mapping[str, Mapping[str, bytes]] = _MODELS,
) -> tuple[Path, Path]:
    """Write a manifest pinning every model in `catalog`, and the files of `model_ids`."""
    config_dir, data_dir = tmp_path / "config", tmp_path / "data"
    config_dir.mkdir()
    entries = [
        manifest_of(*(pin(name, data) for name, data in files.items()), model_id=model_id).models[0]
        for model_id, files in catalog.items()
    ]
    manifest = ModelManifest(version=1, models=tuple(entries))
    (config_dir / MANIFEST_FILENAME).write_text(manifest.model_dump_json())
    root = data_dir / MODELS_DIRNAME
    root.mkdir(mode=0o700, parents=True)
    for model_id in model_ids:
        write_model(root, dict(catalog[model_id]), model_id=model_id)
    return config_dir, data_dir


async def test_verified_models_become_started_engines_that_close(tmp_path: Path) -> None:
    config_dir, data_dir = _install(tmp_path)
    synthesizer = _Synthesizer()
    loaders = _Loaders(synthesizer)

    async with open_speech_engines(config_dir, data_dir, loaders=loaders.as_loaders()) as engines:
        assert engines is not None
        assert isinstance(engines.stt, OfflineSpeechToText)
        assert await engines.stt.transcribe(b"\x00\x00") == "heard"
        assert engines.tts is synthesizer
        assert synthesizer.started
        assert not synthesizer.closed

    assert synthesizer.closed
    assert loaders.loaded == [MOONSHINE_MODEL_ID, PIPER_VOICE_MODEL_ID]


async def test_a_fresh_install_runs_without_voice(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config_dir, data_dir = _install(tmp_path, model_ids=())
    loaders = _Loaders(_Synthesizer())

    with caplog.at_level(logging.INFO):
        async with open_speech_engines(
            config_dir, data_dir, loaders=loaders.as_loaders()
        ) as engines:
            assert engines is None

    assert loaders.loaded == []
    assert "voice.disabled" in caplog.text
    assert "ModelMissingError" in caplog.text


async def test_a_missing_voice_leaves_speech_off(tmp_path: Path) -> None:
    config_dir, data_dir = _install(tmp_path, model_ids=(MOONSHINE_MODEL_ID,))
    loaders = _Loaders(_Synthesizer())

    async with open_speech_engines(config_dir, data_dir, loaders=loaders.as_loaders()) as engines:
        assert engines is None

    assert loaders.loaded == [MOONSHINE_MODEL_ID]


async def test_a_tampered_model_is_never_loaded(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config_dir, data_dir = _install(tmp_path)
    tokens = data_dir / MODELS_DIRNAME / MOONSHINE_MODEL_ID / "tokens.txt"
    tokens.write_bytes(TEXT_BYTES.replace(b"<unk>", b"<bad>"))
    loaders = _Loaders(_Synthesizer())

    with caplog.at_level(logging.INFO):
        async with open_speech_engines(
            config_dir, data_dir, loaders=loaders.as_loaders()
        ) as engines:
            assert engines is None

    assert loaders.loaded == []
    assert "ModelIntegrityError" in caplog.text
    assert any(record.levelno == logging.WARNING for record in caplog.records)


async def test_an_unreadable_manifest_leaves_speech_off(tmp_path: Path) -> None:
    config_dir, data_dir = _install(tmp_path)
    (config_dir / MANIFEST_FILENAME).write_text("models: [")

    async with open_speech_engines(
        config_dir, data_dir, loaders=_Loaders(_Synthesizer()).as_loaders()
    ) as engines:
        assert engines is None


async def test_a_recognizer_that_will_not_load_leaves_speech_off(tmp_path: Path) -> None:
    config_dir, data_dir = _install(tmp_path)
    synthesizer = _Synthesizer()
    loaders = _Loaders(synthesizer, recognizer_fails=True)

    async with open_speech_engines(config_dir, data_dir, loaders=loaders.as_loaders()) as engines:
        assert engines is None

    assert loaders.loaded == [MOONSHINE_MODEL_ID]
    assert not synthesizer.started


async def test_a_worker_that_will_not_start_is_still_closed(tmp_path: Path) -> None:
    config_dir, data_dir = _install(tmp_path)
    synthesizer = _Synthesizer(fail_to_start=True)

    async with open_speech_engines(
        config_dir, data_dir, loaders=_Loaders(synthesizer).as_loaders()
    ) as engines:
        assert engines is None

    assert synthesizer.closed


@pytest.mark.parametrize("voice_id", [KOKORO_VOICE_MODEL_ID, PIPER_VOICE_MODEL_ID])
def test_the_default_synthesizer_is_a_worker_process(tmp_path: Path, voice_id: str) -> None:
    files = {**_MODELS, **_KOKORO}[voice_id]
    voice = verified_stand_in(tmp_path, dict(files), voice_id)

    assert isinstance(SpeechLoaders().synthesizer(voice), SpeechWorker)


async def test_a_cancelled_start_still_closes_the_worker(tmp_path: Path) -> None:
    config_dir, data_dir = _install(tmp_path)
    synthesizer = _Synthesizer(hang_on_start=True)

    async def open_and_hold() -> None:
        loaders = _Loaders(synthesizer).as_loaders()
        async with open_speech_engines(config_dir, data_dir, loaders=loaders):
            pass

    opening = asyncio.create_task(open_and_hold())
    await synthesizer.starting.wait()
    opening.cancel()
    await asyncio.wait({opening})

    assert opening.cancelled()
    assert synthesizer.closed


# Serving voice beside the API


async def _socket_appears(runtime_dir: Path) -> bool:
    socket = runtime_dir / VOICE_DIRECTORY_NAME / SOCKET_NAME
    for _ in range(500):
        if await asyncio.to_thread(socket.exists):
            return True
        await asyncio.sleep(0.01)
    return False


async def test_voice_serves_until_cancelled_then_closes_everything(
    tmp_path: Path, open_daemon: OpenDaemon, runtime_dir: Path
) -> None:
    config_dir, data_dir = _install(tmp_path)
    synthesizer = _Synthesizer()
    open_engines = partial(
        open_speech_engines, config_dir, data_dir, loaders=_Loaders(synthesizer).as_loaders()
    )
    serving = asyncio.create_task(
        serve_voice(
            open_daemon().services,
            open_engines,
            environ={"XDG_RUNTIME_DIR": str(runtime_dir)},
            clock=FakeMonotonicClock(),
        )
    )

    assert await _socket_appears(runtime_dir)
    assert not serving.done()
    serving.cancel()
    await asyncio.wait({serving})

    assert serving.cancelled()
    assert synthesizer.closed


async def test_voice_without_models_returns_and_leaves_the_daemon_alone(
    tmp_path: Path, open_daemon: OpenDaemon, runtime_dir: Path
) -> None:
    config_dir, data_dir = _install(tmp_path, model_ids=())
    loaders = _Loaders(_Synthesizer())

    async with asyncio.timeout(5):
        await serve_voice(
            open_daemon().services,
            partial(open_speech_engines, config_dir, data_dir, loaders=loaders.as_loaders()),
            environ={"XDG_RUNTIME_DIR": str(runtime_dir)},
            clock=FakeMonotonicClock(),
        )

    assert loaders.loaded == []


async def test_voice_without_a_runtime_dir_returns_and_closes_the_engines(
    tmp_path: Path, open_daemon: OpenDaemon
) -> None:
    config_dir, data_dir = _install(tmp_path)
    synthesizer = _Synthesizer()

    async with asyncio.timeout(5):
        await serve_voice(
            open_daemon().services,
            partial(
                open_speech_engines,
                config_dir,
                data_dir,
                loaders=_Loaders(synthesizer).as_loaders(),
            ),
            environ={},
            clock=FakeMonotonicClock(),
        )

    assert synthesizer.started
    assert synthesizer.closed


_EVERY_MODEL = {**_MODELS, **_WHISPERS}


async def test_whisper_turbo_is_preferred_when_it_is_downloaded(tmp_path: Path) -> None:
    config_dir, data_dir = _install(tmp_path, model_ids=tuple(_EVERY_MODEL), catalog=_EVERY_MODEL)
    loaders = _Loaders(_Synthesizer())

    async with open_speech_engines(config_dir, data_dir, loaders=loaders.as_loaders()) as engines:
        assert engines is not None

    assert loaders.loaded == [WHISPER_TURBO_MODEL_ID, PIPER_VOICE_MODEL_ID]


async def test_whisper_small_is_used_while_turbo_is_not_downloaded(tmp_path: Path) -> None:
    installed = (WHISPER_MODEL_ID, MOONSHINE_MODEL_ID, PIPER_VOICE_MODEL_ID)
    config_dir, data_dir = _install(tmp_path, model_ids=installed, catalog=_EVERY_MODEL)
    loaders = _Loaders(_Synthesizer())

    async with open_speech_engines(config_dir, data_dir, loaders=loaders.as_loaders()) as engines:
        assert engines is not None

    assert loaders.loaded == [WHISPER_MODEL_ID, PIPER_VOICE_MODEL_ID]


async def test_a_tampered_turbo_switches_voice_off_instead_of_falling_back(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config_dir, data_dir = _install(tmp_path, model_ids=tuple(_EVERY_MODEL), catalog=_EVERY_MODEL)
    tokens = data_dir / MODELS_DIRNAME / WHISPER_TURBO_MODEL_ID / "turbo-tokens.txt"
    tokens.write_bytes(TEXT_BYTES.replace(b"<unk>", b"<bad>"))
    loaders = _Loaders(_Synthesizer())

    with caplog.at_level(logging.INFO):
        async with open_speech_engines(
            config_dir, data_dir, loaders=loaders.as_loaders()
        ) as engines:
            assert engines is None

    assert loaders.loaded == []
    assert "ModelIntegrityError" in caplog.text


_KOKORO = {
    KOKORO_VOICE_MODEL_ID: {
        "model.onnx": ONNX_BYTES,
        "voices.bin": b"\x00\x00\x80\x3f" * 8,
        "tokens.txt": TEXT_BYTES,
        "lexicon-us-en.txt": TEXT_BYTES,
        "espeak-ng-data/phontab": b"\x80\x00\x00\x00" * 4,
    },
}
_WITH_KOKORO = {**_MODELS, **_KOKORO}


async def test_the_kokoro_voice_is_preferred_when_it_is_downloaded(tmp_path: Path) -> None:
    config_dir, data_dir = _install(tmp_path, model_ids=tuple(_WITH_KOKORO), catalog=_WITH_KOKORO)
    loaders = _Loaders(_Synthesizer())

    async with open_speech_engines(config_dir, data_dir, loaders=loaders.as_loaders()) as engines:
        assert engines is not None

    assert loaders.loaded == [MOONSHINE_MODEL_ID, KOKORO_VOICE_MODEL_ID]


async def test_the_piper_voice_is_used_while_kokoro_is_not_downloaded(tmp_path: Path) -> None:
    config_dir, data_dir = _install(tmp_path, model_ids=tuple(_MODELS), catalog=_WITH_KOKORO)
    loaders = _Loaders(_Synthesizer())

    async with open_speech_engines(config_dir, data_dir, loaders=loaders.as_loaders()) as engines:
        assert engines is not None

    assert loaders.loaded == [MOONSHINE_MODEL_ID, PIPER_VOICE_MODEL_ID]


async def test_a_tampered_kokoro_switches_voice_off_instead_of_falling_back(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    config_dir, data_dir = _install(tmp_path, model_ids=tuple(_WITH_KOKORO), catalog=_WITH_KOKORO)
    tokens = data_dir / MODELS_DIRNAME / KOKORO_VOICE_MODEL_ID / "tokens.txt"
    tokens.write_bytes(TEXT_BYTES.replace(b"<unk>", b"<bad>"))
    loaders = _Loaders(_Synthesizer())

    with caplog.at_level(logging.INFO):
        async with open_speech_engines(
            config_dir, data_dir, loaders=loaders.as_loaders()
        ) as engines:
            assert engines is None

    assert loaders.loaded == [MOONSHINE_MODEL_ID]
    assert "ModelIntegrityError" in caplog.text
