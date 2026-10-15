"""Opening the speech engines from verified models (ADR 0011, 0012, 0013).

Voice is optional. A model that is missing, fails verification or will not load leaves voice
off with a logged reason; it never stops the daemon. Missing models are the normal state of a
fresh install, so they are logged at info, and anything else, which means tampering or a broken
install, at warning.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from orvane.common.log import get_logger
from orvane.models.errors import ModelMissingError, ModelSupplyError
from orvane.models.manifest import MANIFEST_FILENAME, load_manifest
from orvane.models.store import MODELS_DIRNAME, ModelStore, VerifiedModel
from orvane.voice.errors import SpeechEngineError
from orvane.voice.speech_to_text import (
    MOONSHINE_MODEL_ID,
    MoonshineRecognizer,
    OfflineSpeechToText,
    Recognizer,
)
from orvane.voice.text_to_speech import PIPER_VOICE_MODEL_ID, PiperProcess, worker_command
from orvane_daemon.voice import SpeechEngines

_log = get_logger(__name__)


class Synthesizer(Protocol):
    """Text to speech with a lifetime: started before use, closed after."""

    async def start(self) -> None:
        """Get ready to speak, so the first reply is not delayed by loading."""
        ...

    async def synthesize(self, sentence: str) -> bytes:
        """Return `sentence` spoken, in the wire format."""
        ...

    async def aclose(self) -> None:
        """Release whatever `start` acquired."""
        ...


def _piper(voice: VerifiedModel) -> Synthesizer:
    return PiperProcess(worker_command(voice))


@dataclass(frozen=True, slots=True)
class SpeechLoaders:
    """How verified models become engines; real ones by default, fakes in tests."""

    recognizer: Callable[[VerifiedModel], Recognizer] = field(default=MoonshineRecognizer.load)
    synthesizer: Callable[[VerifiedModel], Synthesizer] = field(default=_piper)


@asynccontextmanager
async def open_speech_engines(
    config_dir: Path,
    data_dir: Path,
    *,
    loaders: SpeechLoaders | None = None,
) -> AsyncIterator[SpeechEngines | None]:
    """Yield the speech engines, or None when voice cannot run; close them on exit.

    Args:
        config_dir: Holds the model manifest.
        data_dir: Holds the model store, under `models/`.
        loaders: Turn verified models into engines.
    """
    chosen = loaders or SpeechLoaders()
    synthesizer: Synthesizer | None = None
    engines: SpeechEngines | None = None
    try:
        store = await asyncio.to_thread(_store, config_dir, data_dir)
        recognizer = await asyncio.to_thread(_recognizer, store, chosen)
        synthesizer = chosen.synthesizer(
            await asyncio.to_thread(store.verify, PIPER_VOICE_MODEL_ID)
        )
        await synthesizer.start()
        engines = SpeechEngines(stt=OfflineSpeechToText(recognizer), tts=synthesizer)
    except ModelMissingError as err:
        _log.info("voice.disabled", reason=type(err).__name__)
    except (ModelSupplyError, SpeechEngineError) as err:
        _log.warning("voice.disabled", reason=type(err).__name__)
    try:
        yield engines
    finally:
        if synthesizer is not None:
            await synthesizer.aclose()


def _store(config_dir: Path, data_dir: Path) -> ModelStore:
    return ModelStore(data_dir / MODELS_DIRNAME, load_manifest(config_dir / MANIFEST_FILENAME))


def _recognizer(store: ModelStore, loaders: SpeechLoaders) -> Recognizer:
    return loaders.recognizer(store.verify(MOONSHINE_MODEL_ID))
