"""Opening the speech engines from verified models (ADR 0011, 0012, 0013).

Voice is optional. A model that is missing, fails verification or will not load leaves voice
off with a logged reason; it never stops the daemon. Missing models are the normal state of a
fresh install, so they are logged at info, and anything else, which means tampering or a broken
install, at warning.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Protocol

from orvane.common.clock import MonotonicClock
from orvane.common.log import get_logger
from orvane.models.errors import ModelMissingError, ModelSupplyError, UnknownModelError
from orvane.models.manifest import MANIFEST_FILENAME, load_manifest
from orvane.models.store import MODELS_DIRNAME, ModelStore, VerifiedModel
from orvane.voice.errors import SpeechEngineError
from orvane.voice.speech_to_text import (
    MOONSHINE_MODEL_ID,
    WHISPER_MODEL_ID,
    WHISPER_TURBO_MODEL_ID,
    MoonshineRecognizer,
    OfflineSpeechToText,
    Recognizer,
    WhisperRecognizer,
)
from orvane.voice.streaming_stt import (
    ZIPFORMER_MODEL_ID,
    OnlineEngine,
    ZipformerOnlineEngine,
)
from orvane.voice.text_to_speech import (
    KOKORO_VOICE_MODEL_ID,
    PIPER_VOICE_MODEL_ID,
    SpeechWorker,
    worker_command,
)
from orvane_daemon.composition import DaemonServices
from orvane_daemon.voice import SpeechEngines, start_voice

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


def _voice_worker(voice: VerifiedModel) -> Synthesizer:
    return SpeechWorker(worker_command(voice))


@dataclass(frozen=True, slots=True)
class SpeechLoaders:
    """How verified models become engines; real ones by default, fakes in tests."""

    whisper: Callable[[VerifiedModel], Recognizer] = field(default=WhisperRecognizer.load)
    moonshine: Callable[[VerifiedModel], Recognizer] = field(default=MoonshineRecognizer.load)
    streaming: Callable[[VerifiedModel], OnlineEngine] = field(default=ZipformerOnlineEngine.load)
    synthesizer: Callable[[VerifiedModel], Synthesizer] = field(default=_voice_worker)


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
    async with AsyncExitStack() as cleanup:
        engines: SpeechEngines | None = None
        try:
            store = await asyncio.to_thread(_store, config_dir, data_dir)
            recognizer = await asyncio.to_thread(_recognizer, store, chosen)
            synthesizer = chosen.synthesizer(await asyncio.to_thread(_voice, store))
            cleanup.push_async_callback(synthesizer.aclose)
            await synthesizer.start()
            streaming = await asyncio.to_thread(_streaming_optional, store, chosen)
            engines = SpeechEngines(
                stt=OfflineSpeechToText(recognizer),
                tts=synthesizer,
                streaming=streaming,
            )
        except ModelMissingError as err:
            _log.info("voice.disabled", reason=type(err).__name__)
        except (ModelSupplyError, SpeechEngineError) as err:
            _log.warning("voice.disabled", reason=type(err).__name__)
        yield engines


OpenEngines = Callable[[], AbstractAsyncContextManager[SpeechEngines | None]]
"""Opens the speech engines for as long as voice runs, as `open_speech_engines` does."""


async def serve_voice(
    services: DaemonServices,
    open_engines: OpenEngines,
    *,
    environ: Mapping[str, str],
    clock: MonotonicClock,
) -> None:
    """Open the speech engines and serve voice until cancelled.

    The daemon runs this beside its API, so the API never waits seconds for models to verify
    and load. When voice cannot run, it returns early with the reason logged and everything it
    opened closed.
    """
    async with open_engines() as speech:
        voice = await start_voice(services, speech, environ=environ, clock=clock)
        if voice is None:
            return
        try:
            await asyncio.Event().wait()
        finally:
            await voice.aclose()


def _store(config_dir: Path, data_dir: Path) -> ModelStore:
    return ModelStore(data_dir / MODELS_DIRNAME, load_manifest(config_dir / MANIFEST_FILENAME))


_WHISPERS: Final = (
    (WHISPER_TURBO_MODEL_ID, "whisper-large-v3-turbo"),
    (WHISPER_MODEL_ID, "whisper-small-en"),
)
"""Most accurate first. A model that is not downloaded (or not listed) is skipped; one that fails
its pins is not, so a tampered model switches voice off instead of being quietly replaced."""


_VOICES: Final = (KOKORO_VOICE_MODEL_ID, PIPER_VOICE_MODEL_ID)
"""Most natural first. As with the recognizers, a voice that is not downloaded is skipped and one
that fails its pins is not."""


def _voice(store: ModelStore) -> VerifiedModel:
    """The verified voice to speak with: Kokoro, else Piper.

    Raises:
        ModelMissingError: Neither voice is downloaded.
        ModelSupplyError: The chosen voice failed its pins.
    """
    for model_id in _VOICES[:-1]:
        try:
            voice = store.verify(model_id)
        except (ModelMissingError, UnknownModelError):
            continue
        _log.info("voice.tts_engine", engine=model_id)
        return voice
    _log.info("voice.tts_engine", engine=_VOICES[-1])
    return store.verify(_VOICES[-1])


def _recognizer(store: ModelStore, loaders: SpeechLoaders) -> Recognizer:
    """Prefer Whisper large-v3-turbo, then small.en; fall back to Moonshine without either."""
    for model_id, engine in _WHISPERS:
        try:
            model = store.verify(model_id)
        except (ModelMissingError, UnknownModelError):
            continue
        recognizer = loaders.whisper(model)
        _log.info("voice.stt_engine", engine=engine)
        return recognizer
    _log.info("voice.stt_engine", engine="moonshine", reason="whisper_missing")
    return loaders.moonshine(store.verify(MOONSHINE_MODEL_ID))


def _streaming_optional(store: ModelStore, loaders: SpeechLoaders) -> OnlineEngine | None:
    """Load the streaming Zipformer when present; otherwise log and skip partials streaming."""
    try:
        engine = loaders.streaming(store.verify(ZIPFORMER_MODEL_ID))
    except ModelMissingError:
        _log.info("voice.partials_mode", mode="retranscribe", reason="ModelMissingError")
        return None
    except (ModelSupplyError, SpeechEngineError) as err:
        _log.warning("voice.partials_mode", mode="retranscribe", reason=type(err).__name__)
        return None
    _log.info("voice.partials_mode", mode="streaming")
    return engine
