"""The start-up portrait: Orvane's face in coloured characters, shown when it starts in a terminal.

The face is the shipped portrait (`orvane.common.portrait`), drawn with the mouth closed at the
widest size that fits, centred, with the name below.

It is decoration, so it gets out of the way: it appears only on an interactive terminal (never
in logs or pipes), not in terminals too small to hold it, and not with `ORVANE_NO_BANNER` set.
`NO_COLOR` keeps the glyphs and drops the colour.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Final, TextIO

from orvane.common.portrait import ColorMode, Portrait, PortraitSize, color_mode, paint

MIN_COLUMNS: Final = 40
MIN_ROWS: Final = 20
RESERVED_ROWS: Final = 4
"""Rows left free under the portrait for the name and the first lines of output."""
NAME: Final = "O  R  V  A  N  E"
_NAME_COLOR: Final = (158, 242, 255)
"""The irises' cyan."""


def render(size: PortraitSize, *, color: ColorMode, indent: int = 0) -> str:
    """Draw the closed face of `size`, then the name centred below it."""
    pad = " " * indent
    closed = size.frames[0]
    lines = []
    for glyphs, colors in zip(closed.glyphs, closed.colors, strict=True):
        shown = glyphs.rstrip()  # trailing blanks would only push the cursor
        lines.append(pad + paint(shown, colors[: len(shown)], color))
    name_pad = " " * (indent + max(0, (size.cols - len(NAME)) // 2))
    lines.append("")
    lines.append(name_pad + paint(NAME, (_NAME_COLOR,) * len(NAME), color))
    return "\n".join(lines) + "\n"


def show_banner(
    stream: TextIO,
    environ: Mapping[str, str],
    *,
    size: os.terminal_size | None = None,
) -> bool:
    """Draw the portrait on `stream` if it is an interactive terminal; return whether it did.

    Args:
        stream: Where to draw; nothing is written unless it is a terminal.
        environ: Read for `ORVANE_NO_BANNER`, `NO_COLOR`, `COLORTERM` and `TERM`.
        size: The terminal size; read from `stream` when not given.
    """
    if environ.get("ORVANE_NO_BANNER") or environ.get("TERM") == "dumb" or not stream.isatty():
        return False
    if size is None:
        try:
            size = os.get_terminal_size(stream.fileno())
        except OSError:
            return False
    if size.columns < MIN_COLUMNS or size.lines < MIN_ROWS:
        return False
    drawing = Portrait.load().fit(size.columns, size.lines - RESERVED_ROWS)
    if drawing is None:
        return False
    indent = max(0, (size.columns - drawing.cols) // 2)
    stream.write(render(drawing, color=color_mode(environ), indent=indent))
    stream.flush()
    return True
