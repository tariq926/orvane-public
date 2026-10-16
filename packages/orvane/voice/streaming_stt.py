"""Streaming Zipformer partials via sherpa-onnx OnlineRecognizer (ADR 0017).

Feeds growing turn audio into one online stream so live transcripts do not re-decode the whole
buffer. Final transcripts still come from Moonshine (`OfflineSpeechToText`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from typing import Final, Protocol, Self, final

import sherpa_onnx

from orvane.models.store import VerifiedModel
from orvane.voice.errors import SpeechEngineError
from orvane.voice.protocol import SAMPLE_BYTES, SAMPLE_RATE
from orvane.voice.speech_to_text import pcm_to_floats

ZIPFORMER_MODEL_ID: Final = "zipformer-en-streaming-int8"
DEFAULT_THREADS: Final = 2
_ZIPFORMER_FILES: Final = (
    "encoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
    "decoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
    "joiner-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
    "tokens.txt",
)


class OnlineEngine(Protocol):
    """Blocking online recognition of a single stream."""

    def create_stream(self) -> sherpa_onnx.OnlineStream:
        """Open a new decode stream."""
        ...

    def accept_waveform(
        self, stream: sherpa_onnx.OnlineStream, samples: Sequence[float], sample_rate: int
    ) -> None:
        """Append `samples` to `stream`."""
        ...

    def decode(self, stream: sherpa_onnx.OnlineStream) -> None:
        """Decode while the stream is ready."""
        ...

    def text(self, stream: sherpa_onnx.OnlineStream) -> str:
        """Current hypothesis for `stream`."""
        ...

    def is_endpoint(self, stream: sherpa_onnx.OnlineStream) -> bool:
        """Whether the engine believes the utterance has ended."""
        ...


ZipformerFactory = Callable[..., sherpa_onnx.OnlineRecognizer]


@final
class ZipformerOnlineEngine:
    """Zipformer via sherpa-onnx; the only code that calls OnlineRecognizer."""

    def __init__(self, recognizer: sherpa_onnx.OnlineRecognizer) -> None:
        """Wrap a loaded online recognizer; use `load` from a verified model."""
        self._recognizer = recognizer

    @classmethod
    def load(
        cls,
        model: VerifiedModel,
        *,
        threads: int = DEFAULT_THREADS,
        factory: ZipformerFactory = sherpa_onnx.OnlineRecognizer.from_transducer,
    ) -> Self:
        """Load the streaming Zipformer from `model`. Blocking.

        Raises:
            SpeechEngineError: `model` is not the Zipformer pin, or the runtime refused it.
        """
        if model.entry.id != ZIPFORMER_MODEL_ID:
            raise SpeechEngineError(f"streaming speech to text needs {ZIPFORMER_MODEL_ID}")
        encoder, decoder, joiner, tokens = (str(model.path(name)) for name in _ZIPFORMER_FILES)
        failure: str | None = None
        try:
            recognizer = factory(
                tokens=tokens,
                encoder=encoder,
                decoder=decoder,
                joiner=joiner,
                num_threads=threads,
                sample_rate=SAMPLE_RATE,
                feature_dim=80,
                decoding_method="greedy_search",
                enable_endpoint_detection=True,
            )
        except (RuntimeError, ValueError, TypeError) as err:
            failure = type(err).__name__
        if failure is not None:
            raise SpeechEngineError(f"the streaming speech model failed to load ({failure})")
        return cls(recognizer)

    def create_stream(self) -> sherpa_onnx.OnlineStream:
        """Open a new decode stream."""
        return self._recognizer.create_stream()

    def accept_waveform(
        self, stream: sherpa_onnx.OnlineStream, samples: Sequence[float], sample_rate: int
    ) -> None:
        """Append `samples` to `stream`."""
        stream.accept_waveform(sample_rate, samples)

    def decode(self, stream: sherpa_onnx.OnlineStream) -> None:
        """Decode while the stream is ready."""
        while self._recognizer.is_ready(stream):
            self._recognizer.decode_stream(stream)

    def text(self, stream: sherpa_onnx.OnlineStream) -> str:
        """Current hypothesis for `stream`."""
        return self._recognizer.get_result(stream).strip()

    def is_endpoint(self, stream: sherpa_onnx.OnlineStream) -> bool:
        """Whether the engine believes the utterance has ended."""
        return bool(self._recognizer.is_endpoint(stream))


@final
class StreamingPartialSession:
    """One turn's online stream: feed PCM, read changing text."""

    def __init__(self, engine: OnlineEngine) -> None:
        """Bind `engine`; call `feed` with successive PCM chunks."""
        self._engine = engine
        self._stream = engine.create_stream()
        self._lock = asyncio.Lock()
        self._shown = ""
        self._endpoint = False

    @property
    def endpoint(self) -> bool:
        """Whether the last feed saw an engine endpoint."""
        return self._endpoint

    async def feed(self, pcm: bytes) -> str | None:
        """Accept more wire PCM; return new display text, or None if unchanged.

        Raises:
            SpeechEngineError: The audio is not whole samples, or the engine failed.
        """
        if not pcm:
            return None
        if len(pcm) % SAMPLE_BYTES:
            raise SpeechEngineError("turn audio must be whole 16-bit samples")
        async with self._lock:
            text = await asyncio.to_thread(self._feed_blocking, pcm)
        if text == self._shown:
            return None
        self._shown = text
        return text or None

    def _feed_blocking(self, pcm: bytes) -> str:
        samples = pcm_to_floats(pcm)
        try:
            self._engine.accept_waveform(self._stream, samples, SAMPLE_RATE)
            self._engine.decode(self._stream)
            self._endpoint = self._engine.is_endpoint(self._stream)
            return self._engine.text(self._stream)
        except (RuntimeError, ValueError) as err:
            raise SpeechEngineError(f"streaming recognition failed ({type(err).__name__})") from err
