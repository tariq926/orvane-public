"""What the user said, and what Orvane replied, shown in the audio process's terminal (ADR 0015).

While the user speaks, one line (`you: …`) is rewritten in place with the live transcript. When
the turn ends it is replaced by the final transcript, and each reply sentence follows on its own
line. When output is not a terminal, only the final lines are written.

The text is untrusted: a reply can quote a web page or an email, and the transcript is whatever
the microphone heard. Before anything reaches the terminal, every control and format character
is removed, so no text can move the cursor, recolour the screen or inject escape sequences.

Writing to a terminal can block (a paused terminal, a slow pipe), so the rendered text is handed
to `ConsoleWriter`, whose own thread does the writing, and the event loop never waits on it.
"""

from __future__ import annotations

import queue
import threading
import unicodedata
from collections.abc import Callable
from itertools import accumulate, takewhile
from types import TracebackType
from typing import Final, Self, TextIO, final

from orvane.common.log import get_logger

YOU: Final = "you: "
ORVANE: Final = "orvane: "
_CONTINUATION: Final = " " * len(ORVANE)
_ELLIPSIS: Final = "…"
_CLEAR_LINE: Final = "\r\x1b[2K"
WRITE_QUEUE_LIMIT: Final = 256
"""Pending writes before new ones are dropped; a terminal that far behind is not being read."""
WRITER_STOP_TIMEOUT_S: Final = 1.0

_log = get_logger(__name__)

Write = Callable[[str], None]
Width = Callable[[], int]


def sanitize(text: str) -> str:
    """Return `text` safe to show: control and format characters removed, spacing collapsed.

    Line breaks and tabs become spaces rather than vanishing, so words stay apart.
    """
    kept = "".join(
        " " if char.isspace() else char
        for char in text
        if char.isspace() or not unicodedata.category(char).startswith("C")
    )
    return " ".join(kept.split())


def cells(text: str) -> int:
    """Terminal columns `text` occupies: wide characters take two, combining marks none."""
    return sum(_char_cells(char) for char in text)


def _char_cells(char: str) -> int:
    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1


def fit_tail(text: str, columns: int) -> str:
    """The end of `text` that fits in `columns`, marked with an ellipsis if cut.

    The end is kept because it holds the words just spoken.
    """
    if cells(text) <= columns:
        return text
    budget = columns - cells(_ELLIPSIS)
    widths_from_end = accumulate(_char_cells(char) for char in reversed(text))
    kept = sum(1 for _ in takewhile(lambda used: used <= budget, widths_from_end))
    return _ELLIPSIS + text[len(text) - kept :]


@final
class TerminalDisplay:
    """Renders transcripts and replies as terminal text; every method returns at once."""

    def __init__(self, write: Write, *, live: bool, width: Width) -> None:
        """Bind the output.

        Args:
            write: Takes rendered text; must not block.
            live: Whether output is a terminal, where the live line can be rewritten.
            width: The terminal's current width in columns.
        """
        self._write = write
        self._live = live
        self._width = width
        self._line_showing = False
        self._replying = False

    def partial(self, text: str) -> None:
        """Show what the user has said so far, replacing the previous partial."""
        if not self._live:
            return
        self._replying = False
        line = fit_tail(YOU + sanitize(text), max(self._width() - 1, len(YOU) + 1))
        self._write(_CLEAR_LINE + line)
        self._line_showing = True

    def final(self, text: str) -> None:
        """Show what the user said in the turn; empty text just clears the live line."""
        self._replying = False
        shown = sanitize(text)
        self._write(self._clear() + (f"{YOU}{shown}\n" if shown else ""))

    def reply(self, text: str) -> None:
        """Show one sentence of the reply, continuing the reply's previous sentences."""
        shown = sanitize(text)
        if not shown:
            return
        prefix = _CONTINUATION if self._replying else ORVANE
        self._replying = True
        self._write(f"{self._clear()}{prefix}{shown}\n")

    def _clear(self) -> str:
        """The text that removes the live line, if one is showing."""
        if not self._line_showing:
            return ""
        self._line_showing = False
        return _CLEAR_LINE


@final
class ConsoleWriter:
    """Writes text to a stream from its own thread, so callers never block on the terminal.

    Use as a context manager; leaving it flushes what is queued, waiting at most
    `WRITER_STOP_TIMEOUT_S` for a stuck terminal.
    """

    def __init__(self, stream: TextIO, *, limit: int = WRITE_QUEUE_LIMIT) -> None:
        """Bind the stream; the thread starts on entry.

        Args:
            stream: Where text goes, usually standard output.
            limit: Pending writes kept before new ones are dropped.
        """
        self._stream = stream
        self._pending: queue.Queue[str | None] = queue.Queue(maxsize=limit)
        self._thread = threading.Thread(target=self._run, name="orvane-console", daemon=True)
        self._dropping = False

    def write(self, text: str) -> None:
        """Queue `text`; if the terminal has fallen too far behind, drop it."""
        try:
            self._pending.put_nowait(text)
        except queue.Full:
            if not self._dropping:
                _log.warning("audio.console_behind", limit=self._pending.maxsize)
            self._dropping = True
        else:
            self._dropping = False

    def __enter__(self) -> Self:
        """Start the writing thread."""
        self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Let the thread write what is queued, then stop it."""
        try:
            self._pending.put(None, timeout=WRITER_STOP_TIMEOUT_S)
        except queue.Full:
            return
        self._thread.join(WRITER_STOP_TIMEOUT_S)

    def _run(self) -> None:
        """Write until told to stop; after a failed write, keep draining but write nothing."""
        broken = False
        while (text := self._pending.get()) is not None:
            if broken:
                continue
            try:
                self._stream.write(text)
                self._stream.flush()
            except (OSError, ValueError) as err:
                _log.warning("audio.console_failed", reason=type(err).__name__)
                broken = True
