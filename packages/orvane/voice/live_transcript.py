"""Live transcripts: what the user has said so far, shown while they speak (ADR 0015, 0017).

When a streaming recognizer is available, new PCM is fed into one online stream (ADR 0017).
Otherwise the turn's audio so far is transcribed again every few hundred milliseconds (ADR
0015). A pass starts only after the previous one finished, so slow hardware gets fewer updates
rather than a growing backlog.

The text is for the user's eyes only: it is sent to the audio process for display and never
logged or used to act. The turn's final transcript is still made once, from all its audio.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Final, Protocol

from orvane.common.errors import OrvaneError
from orvane.common.log import get_logger
from orvane.common.secrets_shield import shield
from orvane.voice.errors import ConnectionClosedError
from orvane.voice.protocol import BYTES_PER_SECOND, MAX_TEXT_CHARS

PARTIAL_INTERVAL_S: Final = 0.3
MIN_NEW_AUDIO_BYTES: Final = BYTES_PER_SECOND // 4
"""A quarter second of new speech before another partial pass."""
_ELLIPSIS: Final = "…"

_log = get_logger(__name__)

Transcribe = Callable[[bytes], Awaitable[str]]
SendText = Callable[[str], Awaitable[None]]


class PartialFeeder(Protocol):
    """Feeds new PCM into a streaming recognizer and returns changed text."""

    async def feed(self, pcm: bytes) -> str | None:
        """Accept more wire PCM; return new text, or None if unchanged."""
        ...


def display_text(transcript: str) -> str:
    """Hide secrets in `transcript` and trim it to one display message: its end, marked if cut."""
    text = shield(transcript.strip())
    if len(text) <= MAX_TEXT_CHARS:
        return text
    return _ELLIPSIS + text[-(MAX_TEXT_CHARS - len(_ELLIPSIS)) :]


async def stream_partials(  # noqa: PLR0913
    audio: bytearray,
    transcribe: Transcribe,
    send: SendText,
    *,
    interval_s: float = PARTIAL_INTERVAL_S,
    min_new_bytes: int = MIN_NEW_AUDIO_BYTES,
    feeder: PartialFeeder | None = None,
) -> None:
    """Send the growing transcript whenever it changes, until cancelled.

    Args:
        audio: The turn's audio so far; read, never changed.
        transcribe: Full-buffer transcription used when `feeder` is None.
        send: Delivers a new partial text for display.
        interval_s: Seconds to wait between passes.
        min_new_bytes: New audio needed before another pass.
        feeder: Streaming recognizer session; when set, only new bytes are fed.

    A failed pass ends the partials for the turn (the final transcript is unaffected), and a
    closed connection ends them silently.
    """
    heard = 0
    shown = ""
    while True:
        await asyncio.sleep(interval_s)
        if len(audio) - heard < min_new_bytes:
            continue
        try:
            if feeder is None:
                pcm = bytes(audio)
                heard = len(pcm)
                text = display_text(await transcribe(pcm))
            else:
                chunk = bytes(audio[heard:])
                heard = len(audio)
                fed = await feeder.feed(chunk)
                text = display_text(fed) if fed else ""
            if text and text != shown:
                shown = text
                await send(text)
        except ConnectionClosedError:
            return
        except OrvaneError as err:
            _log.warning("voice.partial_failed", reason=type(err).__name__)
            return
