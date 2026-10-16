"""Speech to text in the daemon: Whisper (preferred) or Moonshine via sherpa-onnx (ADR 0012).

Models load only from a `VerifiedModel`, so every file has matched its pin (ADR 0011).
Decoding is CPU-bound and blocking, so it runs in a worker thread; one turn is decoded at a time,
which bounds CPU use when a barge-in starts a new turn while the old one is still transcribing.

Quiet mic levels are peak-boosted and very short turns are padded so short and long utterances
both decode more reliably. Nothing here logs or raises with the audio, the transcript or a path.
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

WHISPER_MODEL_ID: Final = "whisper-small-en-int8"
MOONSHINE_MODEL_ID: Final = "moonshine-base-en-int8"
DEFAULT_THREADS: Final = 2
_FULL_SCALE: Final = 32768.0
# Boost only when the peak is clearly quiet; leave loud speech alone.
_BOOST_BELOW: Final = 0.35
_TARGET_PEAK: Final = 0.9
_SILENCE_PEAK: Final = 1e-6
# Pad short turns so the encoder sees enough frames (0.25 s at 16 kHz).
_MIN_SAMPLES: Final = SAMPLE_RATE // 4
# Whisper emits this for near-silence (sometimes without a closing bracket).
_MOONSHINE_FILES: Final = (
    "preprocess.onnx",
    "encode.int8.onnx",
    "uncached_decode.int8.onnx",
    "cached_decode.int8.onnx",
    "tokens.txt",
)
_WHISPER_FILES: Final = (
    "small.en-encoder.int8.onnx",
    "small.en-decoder.int8.onnx",
    "small.en-tokens.txt",
)


class Recognizer(Protocol):
    """Blocking speech recognition of one utterance."""

    def recognize(self, samples: Sequence[float], sample_rate: int) -> str:
        """Return the text spoken in `samples` (mono, -1.0 to 1.0)."""
        ...


MoonshineFactory = Callable[..., sherpa_onnx.OfflineRecognizer]
WhisperFactory = Callable[..., sherpa_onnx.OfflineRecognizer]


@final
class WhisperRecognizer:
    """Whisper small.en via sherpa-onnx; preferred finals engine for conversational English."""

    def __init__(self, recognizer: sherpa_onnx.OfflineRecognizer) -> None:
        """Wrap a loaded recognizer; use `load` to create one from a verified model."""
        self._recognizer = recognizer

    @classmethod
    def load(
        cls,
        model: VerifiedModel,
        *,
        threads: int = DEFAULT_THREADS,
        factory: WhisperFactory = sherpa_onnx.OfflineRecognizer.from_whisper,
    ) -> Self:
        """Load Whisper small.en from `model`. Blocking.

        Raises:
            SpeechEngineError: `model` is not Whisper small.en, or the runtime refused to load it.
        """
        if model.entry.id != WHISPER_MODEL_ID:
            raise SpeechEngineError(f"speech to text needs {WHISPER_MODEL_ID}")
        encoder, decoder, tokens = (str(model.path(name)) for name in _WHISPER_FILES)
        failure: str | None = None
        try:
            recognizer = factory(
                encoder=encoder,
                decoder=decoder,
                tokens=tokens,
                language="en",
                task="transcribe",
                num_threads=threads,
            )
        except (RuntimeError, ValueError, TypeError) as err:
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
class MoonshineRecognizer:
    """Moonshine via sherpa-onnx; lightweight fallback when Whisper is not installed."""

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
        return _clean_transcript(text)

    def _decode(self, pcm: bytes) -> str:
        samples = prepare_waveform(pcm)
        failure: str | None = None
        try:
            return self._recognizer.recognize(samples, SAMPLE_RATE)
        except (RuntimeError, ValueError) as err:
            failure = type(err).__name__
        raise SpeechEngineError(f"speech to text failed ({failure})")


def _clean_transcript(text: str) -> str:
    """Collapse whitespace and drop Whisper's blank-audio placeholder."""
    cleaned = " ".join(text.split())
    folded = cleaned.casefold().strip("[] .")
    if folded == "blank_audio" or folded.startswith("blank_audio"):
        return ""
    return cleaned


def pcm_to_floats(pcm: bytes) -> list[float]:
    """Convert wire s16le PCM to mono floats in about -1.0 to 1.0."""
    samples = array.array("h")
    samples.frombytes(pcm)
    if sys.byteorder == "big":
        samples.byteswap()
    return [sample / _FULL_SCALE for sample in samples]


def prepare_waveform(pcm: bytes) -> list[float]:
    """Convert wire PCM, boost quiet peaks, and pad very short turns for the encoder."""
    samples = pcm_to_floats(pcm)
    if not samples:
        return samples
    peak = max(abs(sample) for sample in samples)
    if _SILENCE_PEAK < peak < _BOOST_BELOW:
        gain = _TARGET_PEAK / peak
        samples = [sample * gain for sample in samples]
    if len(samples) < _MIN_SAMPLES:
        samples = samples + [0.0] * (_MIN_SAMPLES - len(samples))
    return samples
