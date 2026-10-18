"""Text to speech through a voice worker process (ADR 0013, ADR 0031).

The voices (Kokoro, preferred, and Piper) phonemise with GPL-licensed espeak-ng, so they never run
inside the daemon. `SpeechWorker` starts a worker (`orvane_tts_kokoro` or `orvane_tts_piper`,
separately licensed programs) with an argument vector and no shell,
exchanges `tts_pipe` frames with it, and treats it as untrusted for availability: every wait
has a timeout, every frame and sentence a size limit, and any misbehaviour kills the worker. The
next sentence starts a fresh one.

The worker's stderr is discarded rather than logged, because it could echo the text it was
given. Nothing here logs or raises with a sentence.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Final, final

from orvane.common.log import get_logger
from orvane.models.store import VerifiedModel
from orvane.voice.errors import ProtocolError, SpeechEngineError
from orvane.voice.protocol import BYTES_PER_SECOND
from orvane.voice.tts_pipe import MAX_SENTENCE_BYTES, PipeKind, encode_pipe_frame, read_pipe_frame

KOKORO_VOICE_MODEL_ID: Final = "kokoro-en-v1.0"
KOKORO_SPEAKER_ID: Final = 16
"""`am_michael`: a US male voice, the clearest on numbers, dates and names in a side-by-side
listen, and the one the user chose. Pinned by a real-model test of the model's speaker table."""
KOKORO_THREADS: Final = 4
"""Measured on a 4-core laptop: 1.7x faster than real time at 4 threads, 1.4x at 2, so a reply
is ready before the previous sentence finishes playing."""
KOKORO_DATA_DIR: Final = "espeak-ng-data"
PIPER_VOICE_MODEL_ID: Final = "piper-en-us-ljspeech-medium"
PIPER_VOICE_FILE: Final = "en_US-ljspeech-medium.onnx"
PIPER_CONFIG_FILE: Final = "en_US-ljspeech-medium.onnx.json"
KOKORO_WORKER_MODULE: Final = "orvane_tts_kokoro"
PIPER_WORKER_MODULE: Final = "orvane_tts_piper"
START_TIMEOUT_S: Final = 30.0
"""Loading a voice takes a second or two; a worker silent for this long is broken."""
SENTENCE_TIMEOUT_S: Final = 20.0
STOP_TIMEOUT_S: Final = 2.0
MAX_SENTENCE_AUDIO_BYTES: Final = 60 * BYTES_PER_SECOND
"""A 400-character sentence is well under 60 seconds of speech."""

_log = get_logger(__name__)

Spawn = Callable[..., Awaitable[asyncio.subprocess.Process]]


def worker_command(voice: VerifiedModel, *, python: str = sys.executable) -> tuple[str, ...]:
    """Return the argument vector that runs `voice`'s worker on its verified files.

    Raises:
        SpeechEngineError: `voice` is neither the Kokoro nor the Piper voice.
    """
    if voice.entry.id == KOKORO_VOICE_MODEL_ID:
        # The phoneme tables' folder, taken from a verified file, so it is the checked one.
        data_dir = voice.path(f"{KOKORO_DATA_DIR}/phontab").parent
        return (
            python,
            "-m",
            KOKORO_WORKER_MODULE,
            "--model",
            str(voice.path("model.onnx")),
            "--voices",
            str(voice.path("voices.bin")),
            "--tokens",
            str(voice.path("tokens.txt")),
            "--lexicon",
            str(voice.path("lexicon-us-en.txt")),
            "--data-dir",
            str(data_dir),
            "--speaker",
            str(KOKORO_SPEAKER_ID),
            "--threads",
            str(KOKORO_THREADS),
        )
    if voice.entry.id == PIPER_VOICE_MODEL_ID:
        return (
            python,
            "-m",
            PIPER_WORKER_MODULE,
            "--model",
            str(voice.path(PIPER_VOICE_FILE)),
            "--config",
            str(voice.path(PIPER_CONFIG_FILE)),
        )
    raise SpeechEngineError(
        f"text to speech needs {KOKORO_VOICE_MODEL_ID} or {PIPER_VOICE_MODEL_ID}"
    )


@final
class SpeechWorker:
    """A `TextToSpeech` backed by one worker process, restarted after any failure."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        start_timeout_s: float = START_TIMEOUT_S,
        sentence_timeout_s: float = SENTENCE_TIMEOUT_S,
        stop_timeout_s: float = STOP_TIMEOUT_S,
        spawn: Spawn = asyncio.create_subprocess_exec,
    ) -> None:
        """Prepare to run `command`; nothing starts until `start` or the first sentence.

        Args:
            command: The worker's argument vector, from `worker_command`.
            start_timeout_s: How long the worker may take to load its voice.
            sentence_timeout_s: How long one sentence may take, end to end.
            stop_timeout_s: How long the worker may take to exit once its input closes.
            spawn: Starts the process; replaced in tests.
        """
        if not command or not Path(command[0]).is_absolute():
            raise SpeechEngineError("the text to speech worker needs an absolute executable")
        self._command = tuple(command)
        self._start_timeout_s = start_timeout_s
        self._sentence_timeout_s = sentence_timeout_s
        self._stop_timeout_s = stop_timeout_s
        self._spawn = spawn
        self._process: asyncio.subprocess.Process | None = None
        self._one_at_a_time = asyncio.Lock()

    async def start(self) -> None:
        """Start the worker and wait until its voice is loaded.

        Raises:
            SpeechEngineError: It could not be started, or did not report ready in time.
        """
        async with self._one_at_a_time:
            await self._ensure_started()

    async def synthesize(self, sentence: str) -> bytes:
        """Return `sentence` spoken, in the wire PCM format.

        Raises:
            SpeechEngineError: The sentence could not be spoken. A worker that reported the
                failure itself keeps running; one that misbehaved is killed and replaced on the
                next call.
        """
        text = sentence.encode("utf-8")
        if len(text) > MAX_SENTENCE_BYTES:
            raise SpeechEngineError("a sentence is too long to speak")
        async with self._one_at_a_time:
            process = await self._ensure_started()
            failure: str | None = None
            try:
                async with asyncio.timeout(self._sentence_timeout_s):
                    return await self._speak(process, text)
            except (TimeoutError, ProtocolError, ConnectionError) as err:
                failure = type(err).__name__
            except asyncio.CancelledError:
                await self._kill()
                raise
            await self._kill()
            raise SpeechEngineError(f"the text to speech worker failed ({failure})")

    async def aclose(self) -> None:
        """Stop the worker: close its input so it exits, and kill it if it lingers."""
        async with self._one_at_a_time:
            process, self._process = self._process, None
            if process is None:
                return
            if process.stdin is not None:
                process.stdin.close()
            exited = False
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), self._stop_timeout_s)
                exited = True
            if not exited:
                await _terminate(process)

    async def _ensure_started(self) -> asyncio.subprocess.Process:
        if self._process is not None and self._process.returncode is None:
            return self._process
        await self._kill()
        failure: str | None = None
        process: asyncio.subprocess.Process | None = None
        try:
            process = await self._spawn(
                *self._command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            async with asyncio.timeout(self._start_timeout_s):
                kind, _ = await read_pipe_frame(_stdout(process))
            if kind is not PipeKind.READY:
                failure = "not ready"
        except (OSError, TimeoutError, ProtocolError) as err:
            failure = type(err).__name__
        except asyncio.CancelledError:
            if process is not None:
                await _terminate(process)
            raise
        if failure is not None or process is None:
            if process is not None:
                await _terminate(process)
            _log.warning("voice.tts_unavailable", reason=failure)
            raise SpeechEngineError(f"the text to speech worker failed to start ({failure})")
        self._process = process
        _log.info("voice.tts_started")
        return process

    async def _speak(self, process: asyncio.subprocess.Process, text: bytes) -> bytes:
        stdin = process.stdin
        if stdin is None:
            raise ProtocolError("the text to speech worker has no input")
        stdin.write(encode_pipe_frame(PipeKind.SPEAK, text))
        await stdin.drain()
        audio = bytearray()
        while True:
            kind, body = await read_pipe_frame(_stdout(process))
            if kind is PipeKind.END:
                return bytes(audio)
            if kind is PipeKind.FAILED:
                raise SpeechEngineError("the text to speech worker could not speak a sentence")
            if kind is not PipeKind.AUDIO:
                raise ProtocolError("unexpected text to speech frame")
            audio += body
            if len(audio) > MAX_SENTENCE_AUDIO_BYTES:
                raise ProtocolError("text to speech audio exceeds the sentence limit")

    async def _kill(self) -> None:
        process, self._process = self._process, None
        if process is not None:
            await _terminate(process)


def _stdout(process: asyncio.subprocess.Process) -> asyncio.StreamReader:
    if process.stdout is None:
        raise ProtocolError("the text to speech worker has no output")
    return process.stdout


async def _terminate(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with suppress(ProcessLookupError):
            process.kill()
    await process.wait()
