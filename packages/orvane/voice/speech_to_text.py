"""Speech to text in the daemon: Whisper (preferred) or Moonshine via sherpa-onnx (ADR 0012).

Models load only from a `VerifiedModel`, so every file has matched its pin (ADR 0011).
Whisper large-v3-turbo is used when installed (opt-in, more accurate), else small.en.
Decoding is CPU-bound and blocking, so it runs in a worker thread; one turn is decoded at a time,
which bounds CPU use when a barge-in starts a new turn while the old one is still transcribing.

Before decoding, low rumble (fans, desk knocks, mains hum) is removed, quiet speech is boosted by
at most a fixed gain, and very short turns are padded. The boost is capped because Whisper,
trained on subtitled video, turns strongly amplified noise into words; for the same reason the
phrases it invents for non-speech ("Thank you.", "[Music]") are dropped. Clipped input cannot be
repaired, so it is reported as a warning that points at the microphone gain.

Nothing here logs or raises with the audio, the transcript or a path.
"""

from __future__ import annotations

import array
import asyncio
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Protocol, Self, final

import numpy as np
import numpy.typing as npt
import sherpa_onnx

from orvane.common.log import get_logger
from orvane.models.store import VerifiedModel
from orvane.voice.errors import SpeechEngineError
from orvane.voice.protocol import SAMPLE_BYTES, SAMPLE_RATE

WHISPER_MODEL_ID: Final = "whisper-small-en-int8"
WHISPER_TURBO_MODEL_ID: Final = "whisper-large-v3-turbo-int8"
"""Whisper large-v3-turbo: far better with accents and connected speech, slower; opt-in."""
MOONSHINE_MODEL_ID: Final = "moonshine-base-en-int8"
DEFAULT_THREADS: Final = 2
TURBO_THREADS: Final = 4
"""Measured on a 4-core laptop (i5-10310U), one 5.5 s turn: 6.1 s at 2 threads, 4.2 s at 4,
5.3 s at 8 (hyperthreads share cores). One thread per physical core of a typical laptop."""
_FULL_SCALE: Final = 32768.0
# Boost only when the peak is clearly quiet; leave loud speech alone.
_BOOST_BELOW: Final = 0.35
_TARGET_PEAK: Final = 0.9
_MAX_BOOST: Final = 8.0
"""At most +18 dB: lifts a quiet speaker without turning a near-silent turn into loud noise."""
_SILENCE_PEAK: Final = 1e-6
# Pad short turns so the encoder sees enough frames (0.25 s at 16 kHz).
_MIN_SAMPLES: Final = SAMPLE_RATE // 4
# Rumble filter: nothing below the stop edge, everything above the pass edge, a linear ramp
# between. The lowest adult voices start near 85 Hz and their harmonics carry the words, so
# intelligibility is unaffected.
_RUMBLE_STOP_HZ: Final = 60.0
_RUMBLE_PASS_HZ: Final = 100.0
# A sample this close to full scale was almost certainly clipped by the gain chain before us.
_CLIP_LEVEL: Final = 32_700
_CLIPPED_WARN_FRACTION: Final = 0.001
# What Whisper emits for audio with no words in it: sound annotations in brackets, parentheses
# or asterisks (an unclosed one runs to the end), and subtitle-style phrases.
_ANNOTATION: Final = re.compile(r"\[[^\]]*(?:\]|$)|\([^)]*(?:\)|$)|\*[^*]*(?:\*|$)")
_PHRASE_BREAK: Final = re.compile(r"[.!?,;]+")
_WORD: Final = re.compile(r"[a-z0-9']+")
_NOISE_PHRASES: Final = frozenset(
    {
        "you",
        "thank you",
        "thanks",
        "bye",
        "thanks for watching",
        "thank you for watching",
        "please subscribe",
    }
)
_MOONSHINE_FILES: Final = (
    "preprocess.onnx",
    "encode.int8.onnx",
    "uncached_decode.int8.onnx",
    "cached_decode.int8.onnx",
    "tokens.txt",
)


@dataclass(frozen=True, slots=True)
class _WhisperBuild:
    """One Whisper model's files and the CPU threads it decodes fastest with."""

    encoder: str
    decoder: str
    tokens: str
    threads: int


_WHISPER_BUILDS: Final[Mapping[str, _WhisperBuild]] = MappingProxyType(
    {
        WHISPER_TURBO_MODEL_ID: _WhisperBuild(
            "turbo-encoder.int8.onnx", "turbo-decoder.int8.onnx", "turbo-tokens.txt", TURBO_THREADS
        ),
        WHISPER_MODEL_ID: _WhisperBuild(
            "small.en-encoder.int8.onnx",
            "small.en-decoder.int8.onnx",
            "small.en-tokens.txt",
            DEFAULT_THREADS,
        ),
    }
)


_log = get_logger(__name__)


class Recognizer(Protocol):
    """Blocking speech recognition of one utterance."""

    def recognize(self, samples: Sequence[float], sample_rate: int) -> str:
        """Return the text spoken in `samples` (mono, -1.0 to 1.0)."""
        ...


MoonshineFactory = Callable[..., sherpa_onnx.OfflineRecognizer]
WhisperFactory = Callable[..., sherpa_onnx.OfflineRecognizer]


@final
class WhisperRecognizer:
    """Whisper (large-v3-turbo or small.en) via sherpa-onnx; the preferred finals engine."""

    def __init__(self, recognizer: sherpa_onnx.OfflineRecognizer) -> None:
        """Wrap a loaded recognizer; use `load` to create one from a verified model."""
        self._recognizer = recognizer

    @classmethod
    def load(
        cls,
        model: VerifiedModel,
        *,
        threads: int | None = None,
        factory: WhisperFactory = sherpa_onnx.OfflineRecognizer.from_whisper,
    ) -> Self:
        """Load a Whisper model from `model`, decoding English only. Blocking.

        Args:
            model: Verified Whisper large-v3-turbo or small.en.
            threads: CPU threads; by default the count measured fastest for that model.
            factory: Builds the runtime recognizer (replaced in tests).

        Raises:
            SpeechEngineError: `model` is not a known Whisper, or the runtime refused to load it.
        """
        build = _WHISPER_BUILDS.get(model.entry.id)
        if build is None:
            raise SpeechEngineError(f"speech to text needs {' or '.join(_WHISPER_BUILDS)}")
        encoder, decoder, tokens = (
            str(model.path(name)) for name in (build.encoder, build.decoder, build.tokens)
        )
        failure: str | None = None
        try:
            recognizer = factory(
                encoder=encoder,
                decoder=decoder,
                tokens=tokens,
                language="en",
                task="transcribe",
                num_threads=build.threads if threads is None else threads,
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
        _warn_if_clipped(pcm)
        samples = prepare_waveform(pcm)
        failure: str | None = None
        try:
            return self._recognizer.recognize(samples, SAMPLE_RATE)
        except (RuntimeError, ValueError) as err:
            failure = type(err).__name__
        raise SpeechEngineError(f"speech to text failed ({failure})")


def _warn_if_clipped(pcm: bytes) -> None:
    """Report clipped input, which no processing here can undo; only the level, never audio."""
    clipped = clipped_fraction(pcm)
    if clipped >= _CLIPPED_WARN_FRACTION:
        _log.warning("voice.input_clipped", percent=round(100 * clipped, 2))


def _clean_transcript(text: str) -> str:
    """Collapse whitespace and drop transcripts Whisper produces for non-speech."""
    cleaned = " ".join(text.split())
    return "" if _is_noise_transcript(cleaned) else cleaned


def _is_noise_transcript(text: str) -> bool:
    """Whether `text` holds only sound annotations or phrases Whisper invents for noise.

    Whisper learned from subtitled video, so a cough, a fan or a closing door often decodes as
    "Thank you.", "you" or "[Music]". None of these is a request Orvane could act on, so dropping
    them loses nothing and keeps a noise turn from being answered. A transcript is dropped only
    when every phrase in it is such a filler; a request that merely contains one is kept.
    """
    folded = text.casefold()
    if folded.strip("[] .").startswith("blank_audio"):
        return True
    unannotated = _ANNOTATION.sub(" ", folded)
    phrases = (" ".join(_WORD.findall(part)) for part in _PHRASE_BREAK.split(unannotated))
    return all(phrase in _NOISE_PHRASES for phrase in phrases if phrase)


def pcm_to_floats(pcm: bytes) -> list[float]:
    """Convert wire s16le PCM to mono floats in about -1.0 to 1.0."""
    samples = array.array("h")
    samples.frombytes(pcm)
    if sys.byteorder == "big":
        samples.byteswap()
    return [sample / _FULL_SCALE for sample in samples]


def clipped_fraction(pcm: bytes) -> float:
    """Return the share of samples in wire PCM at or near full scale, from 0 to 1."""
    raw = np.frombuffer(pcm, dtype="<i2").astype(np.int32)
    if raw.size == 0:
        return 0.0
    return float(np.count_nonzero(np.abs(raw) >= _CLIP_LEVEL)) / raw.size


def prepare_waveform(pcm: bytes) -> list[float]:
    """Convert wire PCM for the encoder: remove rumble, boost quiet speech, pad short turns."""
    raw = np.frombuffer(pcm, dtype="<i2").astype(np.float64) / _FULL_SCALE
    if raw.size == 0:
        return []
    samples = _remove_rumble(raw)
    peak = float(np.max(np.abs(samples)))
    if _SILENCE_PEAK < peak < _BOOST_BELOW:
        samples = samples * min(_TARGET_PEAK / peak, _MAX_BOOST)
    if samples.size < _MIN_SAMPLES:
        samples = np.pad(samples, (0, _MIN_SAMPLES - samples.size))
    return [float(sample) for sample in samples]


def _remove_rumble(samples: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    """High-pass a non-empty turn in the frequency domain; the turn is already fully buffered."""
    spectrum = np.fft.rfft(samples)
    frequencies = np.fft.rfftfreq(samples.size, d=1.0 / SAMPLE_RATE)
    ramp = (frequencies - _RUMBLE_STOP_HZ) / (_RUMBLE_PASS_HZ - _RUMBLE_STOP_HZ)
    filtered: npt.NDArray[np.float64] = np.fft.irfft(
        spectrum * np.clip(ramp, 0.0, 1.0), n=samples.size
    )
    return filtered
