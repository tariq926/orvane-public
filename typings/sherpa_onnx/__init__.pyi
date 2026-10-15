# Type stub for the part of sherpa-onnx (Apache-2.0) Orvane uses; the package ships no types.
# Checked against sherpa-onnx 1.13.8. Keep it to what `orvane.voice.speech_to_text` calls.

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
    def create_stream(self) -> OfflineStream: ...
    def decode_stream(self, s: OfflineStream) -> None: ...
