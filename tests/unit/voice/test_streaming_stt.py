"""Streaming partial session feed semantics."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from orvane.voice.errors import SpeechEngineError
from orvane.voice.streaming_stt import StreamingPartialSession


class _FakeEngine:
    def __init__(self) -> None:
        self.chunks: list[int] = []
        self._text = ""

    def create_stream(self) -> object:
        return object()

    def accept_waveform(self, stream: object, samples: Sequence[float], sample_rate: int) -> None:
        self.chunks.append(len(samples))
        self._text = f"heard {sum(self.chunks)}"

    def decode(self, stream: object) -> None:
        return None

    def text(self, stream: object) -> str:
        return self._text

    def is_endpoint(self, stream: object) -> bool:
        return False


async def test_feed_returns_changed_text_only() -> None:
    session = StreamingPartialSession(_FakeEngine())  # type: ignore[arg-type]
    pcm = b"\x00\x00" * 8
    first = await session.feed(pcm)
    assert first == "heard 8"
    assert await session.feed(pcm) == "heard 16"
    # Same cumulative text if engine returned identical — force by empty
    assert await session.feed(b"") is None


async def test_feed_rejects_odd_pcm() -> None:
    session = StreamingPartialSession(_FakeEngine())  # type: ignore[arg-type]
    with pytest.raises(SpeechEngineError):
        await session.feed(b"\x00")
