"""Live transcripts: what the user has said so far, shown while they speak (ADR 0015).

The speech-to-text model is not a streaming one, but it is fast (about 70 ms per second of
speech on the development machine), so the turn's audio so far is simply transcribed again
every few hundred milliseconds. A pass starts only after the previous one finished, so slow
hardware gets fewer updates rather than a growing backlog.

The text is for the user's eyes only: it is sent to the audio process for display and never
logged or used to act. The turn's final transcript is still made once, from all its audio.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Final

from orvane.common.errors import OrvaneError
from orvane.common.log import get_logger
from orvane.voice.errors import ConnectionClosedError
from orvane.voice.protocol import BYTES_PER_SECOND, MAX_TEXT_CHARS

PARTIAL_INTERVAL_S: Final = 0.3
MIN_NEW_AUDIO_BYTES: Final = BYTES_PER_SECOND // 4
"""A quarter second of new speech before transcribing again; less rarely changes the text."""
_ELLIPSIS: Final = "…"

_log = get_logger(__name__)

Transcribe = Callable[[bytes], Awaitable[str]]
SendText = Callable[[str], Awaitable[None]]


def display_text(transcript: str) -> str:
    """Trim `transcript` to what one display message carries: its end, marked if cut."""
    text = transcript.strip()
    if len(text) <= MAX_TEXT_CHARS:
        return text
    return _ELLIPSIS + text[-(MAX_TEXT_CHARS - len(_ELLIPSIS)) :]


async def stream_partials(
    audio: bytearray,
    transcribe: Transcribe,
    send: SendText,
    *,
    interval_s: float = PARTIAL_INTERVAL_S,
    min_new_bytes: int = MIN_NEW_AUDIO_BYTES,
) -> None:
    """Send the transcript of the growing `audio` whenever it changes, until cancelled.

    Args:
        audio: The turn's audio so far; read, never changed.
        transcribe: Transcribes wire PCM; must not run alongside another transcription.
        send: Delivers a new partial text for display.
        interval_s: Seconds to wait between passes.
        min_new_bytes: New audio needed before another pass.

    A failed pass ends the partials for the turn (the final transcript is unaffected), and a
    closed connection ends them silently.
    """
    heard = 0
    shown = ""
    while True:
        await asyncio.sleep(interval_s)
        if len(audio) - heard < min_new_bytes:
            continue
        pcm = bytes(audio)
        heard = len(pcm)
        try:
            text = display_text(await transcribe(pcm))
            if text and text != shown:
                shown = text
                await send(text)
        except ConnectionClosedError:
            return
        except OrvaneError as err:
            _log.warning("voice.partial_failed", reason=type(err).__name__)
            return
