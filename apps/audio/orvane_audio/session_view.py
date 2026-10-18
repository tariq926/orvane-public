"""Split-screen conversation: portrait on the left, chat on the right (talking face).

Uses an alternate screen so a resize or exit restores the user's terminal. Falls back to
None when the window is too small for a face plus a readable chat column — callers then use
the plain `TerminalDisplay`. Untrusted transcript and reply text is sanitized before paint;
cursor and colour escapes come only from this module and the validated portrait.
"""

from __future__ import annotations

import os
import shutil
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, TextIO, final

from orvane.common.portrait import (
    ColorMode,
    Frame,
    Portrait,
    PortraitSize,
    changes,
    color_mode,
    paint,
)
from orvane_audio.display import ORVANE, YOU, Write, sanitize

GAP: Final = 3
"""Columns between the face and the chat."""
MIN_CHAT: Final = 36
"""Narrowest chat column that still reads."""
STATUS_ROWS: Final = 2
"""Status line plus a blank under it, at the top of the chat panel."""
MAX_CHAT_LINES: Final = 200
"""Scrollback kept in memory; older lines drop."""
_HIDE_CURSOR: Final = "\x1b[?25l"
_SHOW_CURSOR: Final = "\x1b[?25h"
_ALT_ON: Final = "\x1b[?1049h"
_ALT_OFF: Final = "\x1b[?1049l"
_CLEAR: Final = "\x1b[2J"
_HOME: Final = "\x1b[H"
# Erase from the cursor to the end of the line only — never CSI 2 K, which would wipe
# the portrait on the left of the same row.
_ERASE_RIGHT: Final = "\x1b[K"
_STATUS_COLOR: Final = (110, 200, 255)
_YOU_COLOR: Final = (240, 220, 120)
_NAME: Final = "O R V A N E"


class SessionStatus(StrEnum):
    """What Orvane is doing, shown above the chat."""

    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"


@dataclass(frozen=True, slots=True)
class _Line:
    """One wrapped chat line already prefixed (``you: `` / ``orvane: `` / spaces)."""

    prefix: str
    text: str
    color: tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class _Layout:
    """Terminal geometry for one session view."""

    color: ColorMode
    term_cols: int
    term_rows: int
    indent: int


@final
class SessionView:
    """Portrait + conversation on an alternate screen; implements the display Protocol."""

    def __init__(self, write: Write, size: PortraitSize, layout: _Layout) -> None:
        """Bind output; call `open` after construction to enter the alternate screen."""
        self._write = write
        self._size = size
        self._color = layout.color
        self._term_cols = layout.term_cols
        self._term_rows = layout.term_rows
        self._indent = layout.indent
        self._mouth = 0
        self._status = SessionStatus.LISTENING
        self._lines: deque[_Line] = deque(maxlen=MAX_CHAT_LINES)
        self._replying = False
        self._opened = False
        self._live_you_lines = 0
        """How many trailing chat lines belong to the in-progress partial `you:` turn."""

    @classmethod
    def try_create(
        cls,
        write: Write,
        environ: Mapping[str, str],
        *,
        size: os.terminal_size | None = None,
    ) -> SessionView | None:
        """Build a view if the terminal fits a face and chat; otherwise None."""
        if environ.get("ORVANE_NO_BANNER") or environ.get("TERM") == "dumb":
            return None
        if size is None:
            size = shutil.get_terminal_size()
        face_budget = size.columns - GAP - MIN_CHAT
        if face_budget < 1 or size.lines < STATUS_ROWS + 4:
            return None
        drawing = Portrait.load().fit(face_budget, size.lines)
        if drawing is None:
            return None
        if drawing.cols + GAP + MIN_CHAT > size.columns:
            return None
        return cls(
            write,
            drawing,
            _Layout(
                color=color_mode(environ),
                term_cols=size.columns,
                term_rows=size.lines,
                indent=0,
            ),
        )

    @property
    def mouth_frames(self) -> int:
        """How many mouth pictures this face has (for the playback wrapper)."""
        return len(self._size.frames)

    def open(self) -> None:
        """Enter the alternate screen and draw the closed face."""
        self._opened = True
        self._write(_ALT_ON + _HIDE_CURSOR + _CLEAR + _HOME)
        self._redraw()

    def close(self) -> None:
        """Leave the alternate screen and show the cursor again."""
        if not self._opened:
            return
        self._opened = False
        self._write(_SHOW_CURSOR + _ALT_OFF)

    def partial(self, text: str) -> None:
        """Show what the user has said so far (last you-line replaced)."""
        self._status = SessionStatus.LISTENING
        self._replying = False
        shown = sanitize(text)
        self._drop_live_you()
        if shown:
            before = len(self._lines)
            self._append_wrapped(YOU, shown, _YOU_COLOR)
            self._live_you_lines = len(self._lines) - before
        self._redraw_chat_and_status()

    def final(self, text: str) -> None:
        """Show what the user said; empty clears a dangling partial."""
        self._status = SessionStatus.THINKING
        self._replying = False
        self._drop_live_you()
        shown = sanitize(text)
        if shown:
            self._append_wrapped(YOU, shown, _YOU_COLOR)
        self._redraw_chat_and_status()

    def reply(self, text: str) -> None:
        """Show one sentence of the reply."""
        self._status = SessionStatus.SPEAKING
        self._live_you_lines = 0
        shown = sanitize(text)
        if not shown:
            return
        prefix = (" " * len(ORVANE)) if self._replying else ORVANE
        self._replying = True
        self._append_wrapped(prefix, shown, _STATUS_COLOR)
        self._redraw_chat_and_status()

    def set_opening(self, index: int) -> None:
        """Show mouth frame `index` (0 = closed), updating only cells that change."""
        frames = self._size.frames
        index = max(0, min(index, len(frames) - 1))
        if index == self._mouth:
            return
        before = frames[self._mouth]
        after = frames[index]
        self._mouth = index
        self._status = SessionStatus.SPEAKING if index else self._status
        self._paint_mouth_delta(before, after)
        if index == 0 and self._status is SessionStatus.SPEAKING:
            self._status = SessionStatus.LISTENING
            self._draw_status()

    def _paint_mouth_delta(self, before: Frame, after: Frame) -> None:
        left = self._indent + 1
        for run in changes(before, after):
            row = run.row + 1
            col = left + run.col
            painted = paint(run.glyphs, run.colors, self._color)
            self._write(f"\x1b[{row};{col}H{painted}")

    def _drop_live_you(self) -> None:
        """Remove the in-progress partial turn without touching earlier finals."""
        while self._live_you_lines > 0 and self._lines:
            self._lines.pop()
            self._live_you_lines -= 1
        self._live_you_lines = 0

    def _append_wrapped(self, prefix: str, text: str, color: tuple[int, int, int]) -> None:
        width = self._chat_width()
        first_budget = max(1, width - len(prefix))
        cont = " " * len(prefix)
        cont_budget = max(1, width - len(cont))
        words = text.split()
        if not words:
            self._lines.append(_Line(prefix, "", color))
            return
        line = ""
        budget = first_budget
        use_prefix = prefix
        for word in words:
            trial = word if not line else f"{line} {word}"
            if len(trial) <= budget:
                line = trial
                continue
            if line:
                self._lines.append(_Line(use_prefix, line, color))
                use_prefix = cont
                budget = cont_budget
                line = word if len(word) <= budget else word[:budget]
            else:
                self._lines.append(_Line(use_prefix, word[:budget], color))
                use_prefix = cont
                budget = cont_budget
                line = ""
        if line:
            self._lines.append(_Line(use_prefix, line, color))

    def _chat_width(self) -> int:
        return max(MIN_CHAT, self._term_cols - self._indent - self._size.cols - GAP)

    def _chat_left(self) -> int:
        return self._indent + self._size.cols + GAP + 1

    def _redraw(self) -> None:
        self._write(_CLEAR + _HOME)
        self._draw_face()
        self._draw_status()
        self._draw_chat()

    def _redraw_chat_and_status(self) -> None:
        self._draw_status()
        self._draw_chat()

    def _draw_face(self) -> None:
        frame = self._size.frames[self._mouth]
        pad = " " * self._indent
        for row, (glyphs, colors) in enumerate(zip(frame.glyphs, frame.colors, strict=True)):
            shown = glyphs.rstrip()
            line = pad + paint(shown, colors[: len(shown)], self._color)
            self._write(f"\x1b[{row + 1};1H{line}")

    def _draw_status(self) -> None:
        left = self._chat_left()
        title = paint(_NAME, (_STATUS_COLOR,) * len(_NAME), self._color)
        status = paint(self._status.value, (_STATUS_COLOR,) * len(self._status.value), self._color)
        self._write(f"\x1b[1;{left}H{_ERASE_RIGHT}{title}")
        self._write(f"\x1b[2;{left}H{_ERASE_RIGHT}{status}")

    def _draw_chat(self) -> None:
        left = self._chat_left()
        top = STATUS_ROWS + 1
        height = max(1, self._term_rows - STATUS_ROWS)
        visible = list(self._lines)[-height:]
        for offset in range(height):
            row = top + offset
            self._write(f"\x1b[{row};{left}H{_ERASE_RIGHT}")
            if offset >= len(visible):
                continue
            entry = visible[offset]
            shown = entry.prefix + entry.text
            body = paint(shown, (entry.color,) * len(shown), self._color)
            self._write(f"\x1b[{row};{left}H{body}{_ERASE_RIGHT}")


def open_session_view(
    console: TextIO,
    write: Write,
    environ: Mapping[str, str],
) -> SessionView | None:
    """Open a split-screen view when the terminal is a TTY and large enough."""
    if not console.isatty():
        return None
    view = SessionView.try_create(write, environ)
    if view is None:
        return None
    view.open()
    return view
