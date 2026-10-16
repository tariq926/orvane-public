"""Push-to-talk and stop keys for the audio process (ADR 0016).

Phase 2's default is push-to-talk: a turn starts only while the talk key is held
(portal GlobalShortcuts) or toggled on (terminal fallback). The stop key cancels
speech and actions without a model. Preference: `ORVANE_SHORTCUTS=auto|portal|terminal`
(default auto tries the portal, then a focused terminal's Space/Esc).
"""

from __future__ import annotations

import asyncio
import os
import sys
import termios
import threading
import time
import tty
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Protocol, TextIO, final

from orvane.common.log import get_logger

_log = get_logger(__name__)


class MicMode(StrEnum):
    """How the microphone starts and ends turns."""

    PTT = "ptt"
    """Only while the talk key is held (portal) or toggled on (terminal)."""
    OPEN = "open"
    """Voice activity starts turns whenever the process is connected (ambient-sensitive)."""


class ShortcutKind(StrEnum):
    """What the user pressed or released."""

    PTT_DOWN = "ptt_down"
    PTT_UP = "ptt_up"
    DICTATE_DOWN = "dictate_down"
    DICTATE_UP = "dictate_up"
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


def shortcut_preference(environ: dict[str, str] | None = None) -> str:
    """Return `portal`, `terminal`, or `auto` from `ORVANE_SHORTCUTS`."""
    raw = (environ if environ is not None else os.environ).get("ORVANE_SHORTCUTS", "auto")
    if raw in {"auto", "portal", "terminal"}:
        return raw
    _log.warning("audio.shortcuts_preference_unknown", value=raw, using="auto")
    return "auto"


@asynccontextmanager
async def open_shortcuts(
    *,
    stdin: TextIO | None = None,
    environ: dict[str, str] | None = None,
) -> AsyncIterator[ShortcutSource | None]:
    """Open portal GlobalShortcuts when possible, else terminal Space/Esc.

    Args:
        stdin: Where terminal keys are read; defaults to `sys.stdin`.
        environ: Environment for `ORVANE_SHORTCUTS`; defaults to `os.environ`.
    """
    env = environ if environ is not None else dict(os.environ)
    preference = shortcut_preference(env)
    if preference in {"auto", "portal"}:
        from orvane_audio.portal_shortcuts import try_open_portal  # noqa: PLC0415

        portal = await try_open_portal()
        if portal is not None:
            try:
                yield portal
            finally:
                await portal.aclose()
            return
        if preference == "portal":
            _log.warning(
                "audio.no_shortcuts",
                advice=(
                    "portal binding failed; set ORVANE_SHORTCUTS=terminal or ORVANE_MIC_MODE=open"
                ),
            )
            yield None
            return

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


REPEAT_GAP_S: Final = 0.7
"""A key arriving sooner than this after the same key is the keyboard's auto-repeat.

Auto-repeat starts after a delay of 250 to 660 ms (KDE's default is 600) and then sends 25 to
40 keys a second, so the gap must outlast the delay. Between two deliberate taps of the talk
key the user speaks, which takes longer than this."""


@final
class KeyRepeatFilter:
    """Drops the auto-repeat of a held key, so holding Space toggles talk only once.

    A terminal reports no key releases, only characters, and holding a key floods it with
    copies. Every copy of a toggle key flips talk on and off, starting and ending a turn each
    time. A copy that follows the same key within `REPEAT_GAP_S` is dropped, and it restarts
    the gap, so a key held for any length counts once.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        """Use `clock` (seconds, monotonic) to time key arrivals; replaced in tests."""
        self._clock = clock
        self._last: bytes | None = None
        self._at = float("-inf")

    def accept(self, char: bytes) -> bool:
        """Return whether `char` is a new key press rather than a repeat of the last one."""
        now = self._clock()
        repeat = char == self._last and now - self._at < REPEAT_GAP_S
        self._last, self._at = char, now
        return not repeat


@final
class TerminalShortcuts:
    """Space toggles talk; Esc stops. Only works while this terminal is focused.

    Tap Space, speak, tap it again: holding it is fine too, since its auto-repeat is dropped.
    """

    def __init__(self, stream: TextIO) -> None:
        """Bind the stream; call `start` before reading events."""
        self._stream = stream
        self._queue: asyncio.Queue[ShortcutEvent | None] = asyncio.Queue()
        self._talking = False
        self._dictating = False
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
        keys = KeyRepeatFilter()
        while not self._stop.is_set():
            try:
                char = os.read(self._fd, 1)
            except OSError:
                break
            if not char:
                break
            if not keys.accept(char):
                continue
            event = decode_terminal_key(char, talking=self._talking, dictating=self._dictating)
            if event is None:
                continue
            self._talking = event.kind is ShortcutKind.PTT_DOWN
            self._dictating = event.kind is ShortcutKind.DICTATE_DOWN
            loop.call_soon_threadsafe(self._queue.put_nowait, event)


def decode_terminal_key(
    char: bytes, *, talking: bool, dictating: bool = False
) -> ShortcutEvent | None:
    """Map one terminal byte to a shortcut, or None if it is not a bound key."""
    if char in {b" ", b"\r", b"\n"}:
        return ShortcutEvent(ShortcutKind.PTT_UP if talking else ShortcutKind.PTT_DOWN)
    if char in {b"d", b"D"}:
        return ShortcutEvent(ShortcutKind.DICTATE_UP if dictating else ShortcutKind.DICTATE_DOWN)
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
