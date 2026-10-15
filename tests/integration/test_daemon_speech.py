"""The daemon opens speech engines only from verified models, and runs without them otherwise."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path

import pytest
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
from orvane.voice.speech_to_text import MOONSHINE_MODEL_ID, OfflineSpeechToText
from orvane.voice.text_to_speech import PIPER_VOICE_MODEL_ID, PiperProcess
from orvane_daemon.speech import SpeechLoaders, Synthesizer, open_speech_engines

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


class _Recognizer:
    def recognize(self, samples: Sequence[float], sample_rate: int) -> str:
        return "heard"


class _Synthesizer:
    def __init__(self, *, fail_to_start: bool = False) -> None:
        self.fail_to_start = fail_to_start
        self.started = False
        self.closed = False

    async def start(self) -> None:
        if self.fail_to_start:
            raise SpeechEngineError("the worker failed to start")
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
        return SpeechLoaders(recognizer=self.recognizer, synthesizer=self.synthesize_with)


def _install(tmp_path: Path, *, model_ids: Sequence[str] = tuple(_MODELS)) -> tuple[Path, Path]:
    """Write a manifest pinning both models, and the files of `model_ids`; return the dirs."""
    config_dir, data_dir = tmp_path / "config", tmp_path / "data"
    config_dir.mkdir()
    entries = [
        manifest_of(*(pin(name, data) for name, data in files.items()), model_id=model_id).models[0]
        for model_id, files in _MODELS.items()
    ]
    manifest = ModelManifest(version=1, models=tuple(entries))
    (config_dir / MANIFEST_FILENAME).write_text(manifest.model_dump_json())
    root = data_dir / MODELS_DIRNAME
    root.mkdir(mode=0o700, parents=True)
    for model_id in model_ids:
        write_model(root, _MODELS[model_id], model_id=model_id)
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


def test_the_default_synthesizer_is_the_piper_worker(tmp_path: Path) -> None:
    voice = verified_stand_in(tmp_path, _MODELS[PIPER_VOICE_MODEL_ID], PIPER_VOICE_MODEL_ID)

    assert isinstance(SpeechLoaders().synthesizer(voice), PiperProcess)
