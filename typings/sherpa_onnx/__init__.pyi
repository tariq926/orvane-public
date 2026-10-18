# Type stub for the part of sherpa-onnx (Apache-2.0) Orvane uses; the package ships no types.
# Checked against sherpa-onnx 1.13.8. Keep it to what `orvane.voice.speech_to_text` and the
# Kokoro voice worker (`orvane_tts_kokoro`) call.

from collections.abc import Sequence
from typing import Self

class OfflineRecognitionResult:
    text: str

class OfflineStream:
    result: OfflineRecognitionResult
    def accept_waveform(self, sample_rate: int, waveform: Sequence[float]) -> None: ...

class OfflineRecognizer:
    @classmethod
    def from_moonshine(
        cls,
        preprocessor: str,
        encoder: str,
        uncached_decoder: str,
        cached_decoder: str,
        tokens: str,
        num_threads: int = 1,
        decoding_method: str = "greedy_search",
        debug: bool = False,
        provider: str = "cpu",
    ) -> Self: ...
    @classmethod
    def from_whisper(
        cls,
        encoder: str,
        decoder: str,
        tokens: str,
        language: str = "en",
        task: str = "transcribe",
        num_threads: int = 1,
        decoding_method: str = "greedy_search",
        debug: bool = False,
        provider: str = "cpu",
        tail_paddings: int = -1,
    ) -> Self: ...
    def create_stream(self) -> OfflineStream: ...
    def decode_stream(self, s: OfflineStream) -> None: ...

class OnlineStream:
    def accept_waveform(self, sample_rate: int, waveform: Sequence[float]) -> None: ...
    def input_finished(self) -> None: ...

class OnlineRecognizer:
    @classmethod
    def from_transducer(
        cls,
        tokens: str,
        encoder: str,
        decoder: str,
        joiner: str,
        num_threads: int = 1,
        sample_rate: int = 16000,
        feature_dim: int = 80,
        decoding_method: str = "greedy_search",
        enable_endpoint_detection: bool = False,
        debug: bool = False,
        provider: str = "cpu",
    ) -> Self: ...
    def create_stream(self) -> OnlineStream: ...
    def is_ready(self, s: OnlineStream) -> bool: ...
    def decode_stream(self, s: OnlineStream) -> None: ...
    def get_result(self, s: OnlineStream) -> str: ...
    def is_endpoint(self, s: OnlineStream) -> bool: ...
    def reset(self, s: OnlineStream) -> None: ...

# Text to speech, used only by the Kokoro worker process (ADR 0031).

class OfflineTtsKokoroModelConfig:
    def __init__(
        self,
        *,
        model: str,
        voices: str,
        tokens: str,
        data_dir: str,
        lexicon: str = "",
        dict_dir: str = "",
        length_scale: float = 1.0,
        lang: str = "",
    ) -> None: ...

class OfflineTtsModelConfig:
    def __init__(
        self,
        *,
        kokoro: OfflineTtsKokoroModelConfig,
        num_threads: int = 1,
        debug: bool = False,
        provider: str = "cpu",
    ) -> None: ...

class OfflineTtsConfig:
    def __init__(self, *, model: OfflineTtsModelConfig) -> None: ...
    def validate(self) -> bool: ...

class GeneratedAudio:
    samples: Sequence[float]
    sample_rate: int

class OfflineTts:
    def __init__(self, config: OfflineTtsConfig) -> None: ...
    @property
    def sample_rate(self) -> int: ...
    def generate(self, text: str, sid: int = 0, speed: float = 1.0) -> GeneratedAudio: ...
