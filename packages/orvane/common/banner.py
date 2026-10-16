"""The start-up portrait: a figure drawn in digits, shown when Orvane starts in a terminal.

The portrait ships as a grid of per-cell brightness (`portrait.txt`, made by
`scripts/make_portrait.py`). At start-up it is shrunk to fit the terminal and drawn as digits:
brighter cells get denser glyphs and a lighter blue, so the shading reads as depth.

It is decoration, so it gets out of the way: it appears only on an interactive terminal (never
in logs or pipes), not in terminals too small to hold it, and not with `ORVANE_NO_BANNER` set.
`NO_COLOR` keeps the glyphs and drops the colour.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from importlib.resources import files
from typing import Final, Self, TextIO, final

import numpy as np
import numpy.typing as npt

MIN_COLUMNS: Final = 40
MIN_ROWS: Final = 20
RESERVED_ROWS: Final = 4
"""Rows left free under the portrait for the name and the first lines of output."""
_PORTRAIT_FILE: Final = "portrait.txt"
_CUTOFF: Final = 0.16
_LIFT: Final = 0.72
"""Gamma that lifts mid-tones: thin glyphs cover little of a cell and read darker than it."""
_TIERS: Final = (".:", "117", "1001017", "0100108", "08B0")
"""Glyphs from sparse to dense, chosen by brightness; mostly the digits of the original."""
_NAME: Final = "O  R  V  A  N  E"
_RESET: Final = "\x1b[0m"

Brightness = npt.NDArray[np.float64]


class ColorMode(StrEnum):
    """How much colour the terminal can show."""

    TRUECOLOR = "truecolor"
    PALETTE_256 = "256"
    NONE = "none"


def color_mode(environ: Mapping[str, str]) -> ColorMode:
    """Pick the colour mode from the environment, honouring `NO_COLOR` (no-color.org)."""
    if environ.get("NO_COLOR"):
        return ColorMode.NONE
    if environ.get("COLORTERM", "").lower() in {"truecolor", "24bit"}:
        return ColorMode.TRUECOLOR
    return ColorMode.PALETTE_256


@final
@dataclass(frozen=True, slots=True)
class Portrait:
    """Per-cell brightness from 0 to 1, in terminal-cell proportions."""

    brightness: Brightness

    @classmethod
    def load(cls) -> Self:
        """Read the shipped portrait.

        Raises:
            ValueError: The shipped file is malformed (a packaging error).
        """
        text = files("orvane.common").joinpath(_PORTRAIT_FILE).read_text(encoding="ascii")
        return cls.parse(text)

    @classmethod
    def parse(cls, text: str) -> Self:
        """Parse the portrait format written by `scripts/make_portrait.py`.

        Raises:
            ValueError: The size line is missing, or a row has the wrong length or bad hex.
        """
        lines = [line for line in text.splitlines() if line and not line.startswith("#")]
        if not lines:
            raise ValueError("the portrait has no size line")
        cols, rows = (int(part) for part in lines[0].split())
        body = lines[1:]
        if len(body) != rows or any(len(row) != cols * 2 for row in body):
            raise ValueError("the portrait rows do not match its size")
        values = [bytes.fromhex(row) for row in body]
        grid = np.array([list(row) for row in values], dtype=np.float64) / 255.0
        return cls(grid)

    def fit(self, columns: int, rows: int) -> Brightness:
        """Return the portrait shrunk by area averaging to fit `columns` by `rows`, keeping shape.

        It is never enlarged: enlarging would only repeat cells.
        """
        height, width = self.brightness.shape
        scale = min(columns / width, rows / height, 1.0)
        out_w, out_h = max(1, int(width * scale)), max(1, int(height * scale))
        return _area_resize(self.brightness, out_w, out_h)


def _area_resize(grid: Brightness, width: int, height: int) -> Brightness:
    """Average `grid` over `height` by `width` near-equal blocks."""
    row_edges = np.linspace(0, grid.shape[0], height + 1).astype(int)
    col_edges = np.linspace(0, grid.shape[1], width + 1).astype(int)
    sums = np.add.reduceat(np.add.reduceat(grid, row_edges[:-1], axis=0), col_edges[:-1], axis=1)
    counts = np.outer(np.diff(row_edges), np.diff(col_edges))
    resized: Brightness = sums / counts
    return resized


def render(brightness: Brightness, *, color: ColorMode, indent: int = 0) -> str:
    """Draw `brightness` as lines of digits, coloured unless `color` is `NONE`."""
    pad = " " * indent
    lines = [pad + _render_row(y, row, color) for y, row in enumerate(brightness)]
    name_pad = " " * (indent + max(0, (brightness.shape[1] - len(_NAME)) // 2))
    lines.append("")
    lines.append(name_pad + _paint(_NAME, 0.95, color))
    return "\n".join(lines) + "\n"


def _render_row(y: int, row: Brightness, color: ColorMode) -> str:
    cells: list[str] = []
    for x, raw in enumerate(row):
        level = float(raw) ** _LIFT
        if level < _CUTOFF:
            cells.append(" ")
            continue
        tier = _TIERS[min(len(_TIERS) - 1, int(level * len(_TIERS)))]
        cells.append(_paint(tier[_scatter(x, y) % len(tier)], level, color))
    return "".join(cells).rstrip()


def _scatter(x: int, y: int) -> int:
    """A fixed, irregular number per cell, so the digits look scattered but never change."""
    return (x * 73_856_093) ^ (y * 19_349_663) ^ (x * y * 83_492_791)


def _paint(text: str, level: float, color: ColorMode) -> str:
    """Wrap `text` in the blue for `level`: dark blue when dim, near white when bright."""
    if color is ColorMode.NONE:
        return text
    red = round(255 * level**1.9)
    green = round(255 * level**1.25)
    blue = round(255 * min(1.0, level**0.75 * 1.05))
    if color is ColorMode.TRUECOLOR:
        code = f"38;2;{red};{green};{blue}"
    else:
        cube = 16 + 36 * round(red / 51) + 6 * round(green / 51) + round(blue / 51)
        code = f"38;5;{cube}"
    return f"\x1b[1;{code}m{text}{_RESET}"  # bold: thicker strokes read brighter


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
    grid = Portrait.load().fit(size.columns, size.lines - RESERVED_ROWS)
    indent = max(0, (size.columns - grid.shape[1]) // 2)
    stream.write(render(grid, color=color_mode(environ), indent=indent))
    stream.flush()
    return True
