"""Push-to-talk and stop keys for the audio process (ADR 0016).

Phase 2's default is push-to-talk: a turn starts only while the talk key is toggled on.
The stop key cancels speech and actions without a model. This module reads keys from the
audio process's terminal (Space toggles talk, Esc stops). xdg-desktop-portal GlobalShortcuts
(hold-to-talk system-wide) is the preferred binding on Linux desktops that support it and is
wired in a follow-up; until then, run `orvane-audio` in a focused terminal or set
`ORVANE_MIC_MODE=open` for always-on voice activity.
"""

from __future__ import annotations

import asyncio
import os
import sys
import termios
import threading
import tty
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, TextIO, final

from orvane.common.log import get_logger

_log = get_logger(__name__)


class MicMode(StrEnum):
    """How the microphone starts and ends turns."""

    PTT = "ptt"
    """Only while the talk key is toggled on (or held, once the portal is wired)."""
    OPEN = "open"
    """Voice activity starts turns whenever the process is connected (ambient-sensitive)."""


class ShortcutKind(StrEnum):
    """What the user pressed or released."""

    PTT_DOWN = "ptt_down"
    PTT_UP = "ptt_up"
    STOP = "stop"


@dataclass(frozen=True, slots=True)
class ShortcutEvent:
    """One press or release the audio client must act on."""

    kind: ShortcutKind


class ShortcutSource(Protocol):
    """Delivers shortcut events until closed."""

    def events(self) -> AsyncIterator[ShortcutEvent]:
        """Yield each press and release; ends when the source is closed."""
        ...


def mic_mode(environ: dict[str, str] | None = None) -> MicMode:
    """Return the configured microphone mode; unknown values become push-to-talk."""
    raw = (environ if environ is not None else os.environ).get("ORVANE_MIC_MODE", MicMode.PTT)
    try:
        return MicMode(raw)
    except ValueError:
        _log.warning("audio.mic_mode_unknown", value=raw, using=MicMode.PTT.value)
        return MicMode.PTT


@asynccontextmanager
async def open_shortcuts(*, stdin: TextIO | None = None) -> AsyncIterator[ShortcutSource | None]:
    """Open terminal shortcuts when `stdin` is a TTY; otherwise None.

    Args:
        stdin: Where keys are read; defaults to `sys.stdin`.
    """
    stream = sys.stdin if stdin is None else stdin
    if stream.isatty():
        terminal = TerminalShortcuts(stream)
        await terminal.start()
        try:
            yield terminal
        finally:
            await terminal.aclose()
        return
    _log.warning(
        "audio.no_shortcuts",
        advice="set ORVANE_MIC_MODE=open or run orvane-audio in a terminal for Space/Esc",
    )
    yield None


async def _queue_events(
    queue: asyncio.Queue[ShortcutEvent | None],
) -> AsyncIterator[ShortcutEvent]:
    while True:
        event = await queue.get()
        if event is None:
            return
        yield event


@final
class TerminalShortcuts:
    """Space toggles talk; Esc stops. Only works while this terminal is focused."""

    def __init__(self, stream: TextIO) -> None:
        """Bind the stream; call `start` before reading events."""
        self._stream = stream
        self._queue: asyncio.Queue[ShortcutEvent | None] = asyncio.Queue()
        self._talking = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._fd = -1
        self._saved: list[int | list[bytes | int]] | None = None

    async def start(self) -> None:
        """Put the terminal in cbreak and start reading keys."""
        loop = asyncio.get_running_loop()
        self._fd = self._stream.fileno()
        self._saved = termios.tcgetattr(self._fd)
        tty.setcbreak(self._fd)
        self._thread = threading.Thread(
            target=self._read, args=(loop,), name="orvane-keys", daemon=True
        )
        self._thread.start()
        _log.info("audio.shortcuts", source="terminal", ptt="Space (toggle)", stop="Esc")

    async def aclose(self) -> None:
        """Restore the terminal and stop the reader."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(1.0)
        if self._saved is not None and self._fd >= 0:
            with suppress(termios.error, OSError):
                termios.tcsetattr(self._fd, termios.TCSADRAIN, self._saved)
        await self._queue.put(None)

    def events(self) -> AsyncIterator[ShortcutEvent]:
        """Yield each key event until `aclose`."""
        return _queue_events(self._queue)

    def _read(self, loop: asyncio.AbstractEventLoop) -> None:
        while not self._stop.is_set():
            try:
                char = os.read(self._fd, 1)
            except OSError:
                break
            if not char:
                break
            event = decode_terminal_key(char, talking=self._talking)
            if event is None:
                continue
            self._talking = event.kind is ShortcutKind.PTT_DOWN
            loop.call_soon_threadsafe(self._queue.put_nowait, event)


def decode_terminal_key(char: bytes, *, talking: bool) -> ShortcutEvent | None:
    """Map one terminal byte to a shortcut, or None if it is not a bound key."""
    if char in {b" ", b"\r", b"\n"}:
        return ShortcutEvent(ShortcutKind.PTT_UP if talking else ShortcutKind.PTT_DOWN)
    if char == b"\x1b":
        return ShortcutEvent(ShortcutKind.STOP)
    return None


@final
class QueueShortcuts:
    """A shortcut source driven by a test or another producer."""

    def __init__(self) -> None:
        """Start empty; the producer calls `push`."""
        self._queue: asyncio.Queue[ShortcutEvent | None] = asyncio.Queue()

    def push(self, event: ShortcutEvent) -> None:
        """Enqueue one event for the client."""
        self._queue.put_nowait(event)

    def close(self) -> None:
        """End the event stream."""
        self._queue.put_nowait(None)

    def events(self) -> AsyncIterator[ShortcutEvent]:
        """Yield each pushed event until `close`."""
        return _queue_events(self._queue)
