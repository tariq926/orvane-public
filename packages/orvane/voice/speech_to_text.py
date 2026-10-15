"""Speech to text in the daemon: Moonshine through sherpa-onnx, from a verified model (ADR 0012).

The model loads only from a `VerifiedModel`, so every file has matched its pin (ADR 0011).
Decoding is CPU-bound and blocking, so it runs in a worker thread; one turn is decoded at a time,
which bounds CPU use when a barge-in starts a new turn while the old one is still transcribing.

Nothing here logs or raises with the audio, the transcript or a filesystem path.
"""

from __future__ import annotations

import array
import asyncio
import sys
from collections.abc import Callable, Sequence
from typing import Final, Protocol, Self, final

import sherpa_onnx

from orvane.models.store import VerifiedModel
from orvane.voice.errors import SpeechEngineError
from orvane.voice.protocol import SAMPLE_BYTES, SAMPLE_RATE

MOONSHINE_MODEL_ID: Final = "moonshine-base-en-int8"
DEFAULT_THREADS: Final = 2
_FULL_SCALE: Final = 32768.0
_MOONSHINE_FILES: Final = (
    "preprocess.onnx",
    "encode.int8.onnx",
    "uncached_decode.int8.onnx",
    "cached_decode.int8.onnx",
    "tokens.txt",
)


class Recognizer(Protocol):
    """Blocking speech recognition of one utterance."""

    def recognize(self, samples: Sequence[float], sample_rate: int) -> str:
        """Return the text spoken in `samples` (mono, -1.0 to 1.0)."""
        ...


MoonshineFactory = Callable[..., sherpa_onnx.OfflineRecognizer]


@final
class MoonshineRecognizer:
    """Moonshine via sherpa-onnx; the only code that calls into sherpa-onnx."""

    def __init__(self, recognizer: sherpa_onnx.OfflineRecognizer) -> None:
        """Wrap a loaded recognizer; use `load` to create one from a verified model."""
        self._recognizer = recognizer

    @classmethod
    def load(
        cls,
        model: VerifiedModel,
        *,
        threads: int = DEFAULT_THREADS,
        factory: MoonshineFactory = sherpa_onnx.OfflineRecognizer.from_moonshine,
    ) -> Self:
        """Load Moonshine from `model`. Blocking: takes about a second.

        Args:
            model: The verified `moonshine-base-en-int8` model.
            threads: CPU threads for inference.
            factory: Builds the recognizer; replaced in tests.

        Raises:
            SpeechEngineError: `model` is not Moonshine, or the runtime refused to load it.
        """
        if model.entry.id != MOONSHINE_MODEL_ID:
            raise SpeechEngineError(f"speech to text needs {MOONSHINE_MODEL_ID}")
        preprocess, encode, uncached, cached, tokens = (
            str(model.path(name)) for name in _MOONSHINE_FILES
        )
        failure: str | None = None
        try:
            recognizer = factory(
                preprocessor=preprocess,
                encoder=encode,
                uncached_decoder=uncached,
                cached_decoder=cached,
                tokens=tokens,
                num_threads=threads,
            )
        except (RuntimeError, ValueError) as err:
            failure = type(err).__name__
        if failure is not None:
            raise SpeechEngineError(f"the speech to text model failed to load ({failure})")
        return cls(recognizer)

    def recognize(self, samples: Sequence[float], sample_rate: int) -> str:
        """Decode one utterance; see `Recognizer.recognize`."""
        stream = self._recognizer.create_stream()
        stream.accept_waveform(sample_rate, samples)
        self._recognizer.decode_stream(stream)
        return stream.result.text


@final
class OfflineSpeechToText:
    """A `SpeechToText` that decodes each whole turn once it has ended."""

    def __init__(self, recognizer: Recognizer) -> None:
        """Serve transcriptions from `recognizer`, one at a time."""
        self._recognizer = recognizer
        self._one_at_a_time = asyncio.Lock()

    async def transcribe(self, pcm: bytes) -> str:
        """Return what was said in `pcm` (wire format), or an empty string.

        Raises:
            SpeechEngineError: The audio is not whole samples, or the engine failed.
        """
        if len(pcm) % SAMPLE_BYTES:
            raise SpeechEngineError("turn audio must be whole 16-bit samples")
        async with self._one_at_a_time:
            text = await asyncio.to_thread(self._decode, pcm)
        return " ".join(text.split())

    def _decode(self, pcm: bytes) -> str:
        floats = pcm_to_floats(pcm)
        failure: str | None = None
        try:
            return self._recognizer.recognize(floats, SAMPLE_RATE)
        except (RuntimeError, ValueError) as err:
            failure = type(err).__name__
        raise SpeechEngineError(f"speech to text failed ({failure})")


def pcm_to_floats(pcm: bytes) -> list[float]:
    """Convert wire s16le PCM to mono floats in about -1.0 to 1.0."""
    samples = array.array("h")
    samples.frombytes(pcm)
    if sys.byteorder == "big":
        samples.byteswap()
    return [sample / _FULL_SCALE for sample in samples]
