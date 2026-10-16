"""Live transcripts: re-transcribing the growing turn audio for display (ADR 0015)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

import pytest

from orvane.common.errors import OrvaneError
from orvane.voice.errors import ConnectionClosedError
from orvane.voice.live_transcript import display_text, stream_partials
from orvane.voice.protocol import MAX_TEXT_CHARS

_INTERVAL_S = 0.001
_MIN_NEW = 4
_TIMEOUT_S = 5
_PRIVATE = "my bank pin is 4921"


class _TranscribeError(OrvaneError):
    """A fake transcription failure."""


@dataclass
class _Engine:
    """Answers each transcription from a script, then stops the stream once it runs out."""

    replies: list[str | OrvaneError]
    heard: list[bytes] = field(default_factory=list)
    sent: list[str] = field(default_factory=list)
    done: asyncio.Event = field(default_factory=asyncio.Event)

    async def transcribe(self, pcm: bytes) -> str:
        self.heard.append(pcm)
        if not self.replies:
            self.done.set()
            await asyncio.Event().wait()
        reply = self.replies.pop(0)
        if isinstance(reply, OrvaneError):
            raise reply
        return reply

    async def send(self, text: str) -> None:
        self.sent.append(text)


async def _stream(engine: _Engine, audio: bytearray, *, grow: bytes = b"") -> None:
    """Run the stream, adding `grow` before every pass, until it ends or the script runs out."""

    async def transcribe(pcm: bytes) -> str:
        reply = await engine.transcribe(pcm)
        audio.extend(grow)
        return reply

    task = asyncio.create_task(
        stream_partials(
            audio, transcribe, engine.send, interval_s=_INTERVAL_S, min_new_bytes=_MIN_NEW
        )
    )
    async with asyncio.timeout(_TIMEOUT_S):
        await asyncio.wait(
            {task, asyncio.create_task(engine.done.wait())}, return_when="FIRST_COMPLETED"
        )
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


# display_text


def test_display_text_is_trimmed() -> None:
    assert display_text("  make a folder \n") == "make a folder"


def test_display_text_at_the_limit_is_kept_whole() -> None:
    text = "a" * MAX_TEXT_CHARS

    assert display_text(text) == text


def test_long_display_text_keeps_its_end_and_marks_the_cut() -> None:
    text = "start " + "b" * MAX_TEXT_CHARS + " end"

    shown = display_text(text)

    assert len(shown) == MAX_TEXT_CHARS
    assert shown.startswith("…")
    assert shown.endswith(" end")


# stream_partials


async def test_each_new_text_is_sent_once() -> None:
    engine = _Engine(["make", "make", "make a folder"])

    await _stream(engine, bytearray(b"\x00" * _MIN_NEW), grow=b"\x00" * _MIN_NEW)

    assert engine.sent == ["make", "make a folder"]


async def test_blank_text_is_not_sent() -> None:
    engine = _Engine(["  ", "hello"])

    await _stream(engine, bytearray(b"\x00" * _MIN_NEW), grow=b"\x00" * _MIN_NEW)

    assert engine.sent == ["hello"]


async def test_audio_is_not_transcribed_again_until_enough_is_new() -> None:
    audio = bytearray(b"\x01" * _MIN_NEW)
    engine = _Engine(["one"])
    task = asyncio.create_task(
        stream_partials(
            audio, engine.transcribe, engine.send, interval_s=_INTERVAL_S, min_new_bytes=_MIN_NEW
        )
    )
    for _ in range(20):
        await asyncio.sleep(_INTERVAL_S)
    heard_before_growth = list(engine.heard)

    audio.extend(b"\x02" * _MIN_NEW)
    await asyncio.wait_for(engine.done.wait(), _TIMEOUT_S)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert heard_before_growth == [b"\x01" * _MIN_NEW]
    assert engine.heard == [b"\x01" * _MIN_NEW, b"\x01" * _MIN_NEW + b"\x02" * _MIN_NEW]
    assert engine.sent == ["one"]


async def test_too_little_audio_is_never_transcribed() -> None:
    engine = _Engine([])
    task = asyncio.create_task(
        stream_partials(
            bytearray(b"\x00" * (_MIN_NEW - 1)),
            engine.transcribe,
            engine.send,
            interval_s=_INTERVAL_S,
            min_new_bytes=_MIN_NEW,
        )
    )
    for _ in range(20):
        await asyncio.sleep(_INTERVAL_S)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    assert engine.heard == []


async def test_a_failed_pass_ends_the_partials_and_logs_only_the_error_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = _Engine([_TranscribeError(_PRIVATE)])

    with caplog.at_level(logging.DEBUG):
        await stream_partials(
            bytearray(b"\x00" * _MIN_NEW),
            engine.transcribe,
            engine.send,
            interval_s=_INTERVAL_S,
            min_new_bytes=_MIN_NEW,
        )

    assert "voice.partial_failed" in caplog.text
    assert "_TranscribeError" in caplog.text
    assert _PRIVATE not in caplog.text
    assert engine.sent == []


async def test_a_closed_connection_ends_the_partials_quietly(
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = _Engine(["hello"])

    async def closed(_text: str) -> None:
        raise ConnectionClosedError("audio process hung up")

    with caplog.at_level(logging.DEBUG):
        await stream_partials(
            bytearray(b"\x00" * _MIN_NEW),
            engine.transcribe,
            closed,
            interval_s=_INTERVAL_S,
            min_new_bytes=_MIN_NEW,
        )

    assert "voice.partial_failed" not in caplog.text
