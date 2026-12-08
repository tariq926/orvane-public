"""Orvane's portrait: a generic ORVANE logo drawn in coloured characters, with level-meter frames.

The portrait ships as `portrait.json`, made by `scripts/make_portrait.py` from built-in block
letters (no source picture), so no image library is needed at run time. It holds the logo at
several widths, and for each width a few level-meter openings that stand in for a talking mouth,
stored as the rows that differ from the closed frame.

The data is written straight to a terminal, so it is validated before use: glyphs must be
printable ASCII (an escape or control character hidden in the art would reach the terminal),
and every row, colour and mouth frame must match its size.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from importlib.resources import files
from typing import Annotated, Final, Literal, Self, final

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

PORTRAIT_FILE: Final = "portrait.json"
_PRINTABLE: Final = re.compile(r"[ -~]*")
_HEX_ROW: Final = re.compile(r"(?:[0-9a-f]{6})*")
_RESET: Final = "\x1b[0m"
_CUBE_LEVELS: Final = (0, 95, 135, 175, 215, 255)
"""The xterm 256-colour cube's channel values."""

RGB = tuple[int, int, int]


class ColorMode(StrEnum):
    """How much colour the terminal shows."""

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
class Frame:
    """One picture of the face: rows of glyphs, and each glyph's colour."""

    glyphs: tuple[str, ...]
    colors: tuple[tuple[RGB, ...], ...]


@final
@dataclass(frozen=True, slots=True)
class PortraitSize:
    """The face drawn at one width.

    Attributes:
        cols: Width in terminal cells.
        rows: Height in terminal cells.
        lip_row: The row of the line between the lips; opening the mouth changes only it and
            the rows below.
        frames: The mouth closed, then each opening, wider and wider.
    """

    cols: int
    rows: int
    lip_row: int
    frames: tuple[Frame, ...]


@final
@dataclass(frozen=True, slots=True)
class Run:
    """Neighbouring cells of one row that change between two frames."""

    row: int
    col: int
    glyphs: str
    colors: tuple[RGB, ...]


@final
@dataclass(frozen=True, slots=True)
class Portrait:
    """Every width the face was drawn at, narrowest first."""

    sizes: tuple[PortraitSize, ...]

    @classmethod
    def load(cls) -> Self:
        """Read the shipped portrait.

        Raises:
            ValueError: The shipped file is malformed (a packaging error).
        """
        text = files("orvane.common").joinpath(PORTRAIT_FILE).read_text(encoding="ascii")
        return cls.parse(text)

    @classmethod
    def parse(cls, text: str) -> Self:
        """Parse and check the format written by `scripts/make_portrait.py`.

        Raises:
            ValueError: The document is not a valid portrait. The message names no content.
        """
        failed = False
        try:
            document = _Document.model_validate_json(text)
        except ValidationError:
            failed = True
        if failed:
            # Raised outside the handler so nothing from the data is chained.
            raise ValueError("the portrait data is malformed")
        sizes = sorted((_size(entry) for entry in document.sizes), key=lambda size: size.cols)
        return cls(tuple(sizes))

    def fit(self, cols: int, rows: int) -> PortraitSize | None:
        """The widest drawing that fits in `cols` by `rows` cells, or None if none does."""
        fitting = [size for size in self.sizes if size.cols <= cols and size.rows <= rows]
        return fitting[-1] if fitting else None


def changes(before: Frame, after: Frame) -> tuple[Run, ...]:
    """The runs of cells that differ between two frames of the same size, row by row."""
    runs: list[Run] = []
    for row, (old_glyphs, old_colors, new_glyphs, new_colors) in enumerate(
        zip(before.glyphs, before.colors, after.glyphs, after.colors, strict=True)
    ):
        col = 0
        while col < len(new_glyphs):
            if (old_glyphs[col], old_colors[col]) == (new_glyphs[col], new_colors[col]):
                col += 1
                continue
            end = col
            while end < len(new_glyphs) and (old_glyphs[end], old_colors[end]) != (
                new_glyphs[end],
                new_colors[end],
            ):
                end += 1
            runs.append(Run(row, col, new_glyphs[col:end], new_colors[col:end]))
            col = end
    return tuple(runs)


def paint(glyphs: str, colors: Sequence[RGB], mode: ColorMode) -> str:
    """`glyphs` with each one in its colour (bold, so thin strokes read brighter).

    Neighbours of one colour share one escape, which keeps a full redraw small.
    """
    if mode is ColorMode.NONE:
        return glyphs
    parts: list[str] = []
    current: RGB | None = None
    for glyph, color in zip(glyphs, colors, strict=True):
        if glyph != " " and color != current:
            parts.append(f"\x1b[1;{_code(color, mode)}m")
            current = color
        parts.append(glyph)
    return "".join(parts) + _RESET


def _code(color: RGB, mode: ColorMode) -> str:
    red, green, blue = color
    if mode is ColorMode.TRUECOLOR:
        return f"38;2;{red};{green};{blue}"
    cube = [min(range(6), key=lambda i: abs(_CUBE_LEVELS[i] - value)) for value in color]
    return f"38;5;{16 + 36 * cube[0] + 6 * cube[1] + cube[2]}"


# The file format, checked at the boundary


_STRICT: Final = ConfigDict(frozen=True, extra="forbid", strict=True)


class _Mouth(BaseModel):
    model_config = _STRICT

    from_row: int = Field(ge=1)
    glyphs: tuple[str, ...]
    colors: tuple[str, ...]


class _Size(BaseModel):
    model_config = _STRICT

    cols: int = Field(ge=1, le=400)
    rows: int = Field(ge=2, le=300)
    lip_row: int = Field(ge=1)
    glyphs: tuple[str, ...]
    colors: tuple[str, ...]
    mouth: tuple[_Mouth, ...]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if not self.lip_row < self.rows:
            raise ValueError("the lip row is outside the face")
        _check_rows(self.glyphs, self.colors, rows=self.rows, cols=self.cols)
        for mouth in self.mouth:
            if not mouth.from_row < self.rows:
                raise ValueError("an opening starts below the face")
            _check_rows(mouth.glyphs, mouth.colors, rows=self.rows - mouth.from_row, cols=self.cols)
        return self


class _Document(BaseModel):
    model_config = _STRICT

    version: Literal[2]
    note: str
    cell_aspect: float = Field(gt=0)
    sizes: Annotated[tuple[_Size, ...], Field(min_length=1, max_length=16)]


def _check_rows(glyphs: Sequence[str], colors: Sequence[str], *, rows: int, cols: int) -> None:
    if len(glyphs) != rows or len(colors) != rows:
        raise ValueError("the row count does not match")
    for row in glyphs:
        if len(row) != cols or not _PRINTABLE.fullmatch(row):
            raise ValueError("a row is the wrong width or not printable ASCII")
    for row in colors:
        if len(row) != 6 * cols or not _HEX_ROW.fullmatch(row):
            raise ValueError("a colour row is the wrong width or not hex")


def _colors(row: str) -> tuple[RGB, ...]:
    return tuple(
        (int(row[i : i + 2], 16), int(row[i + 2 : i + 4], 16), int(row[i + 4 : i + 6], 16))
        for i in range(0, len(row), 6)
    )


def _size(entry: _Size) -> PortraitSize:
    closed = Frame(entry.glyphs, tuple(_colors(row) for row in entry.colors))
    frames = [closed]
    for mouth in entry.mouth:
        start = mouth.from_row
        frames.append(
            Frame(
                closed.glyphs[:start] + mouth.glyphs,
                closed.colors[:start] + tuple(_colors(row) for row in mouth.colors),
            )
        )
    return PortraitSize(entry.cols, entry.rows, entry.lip_row, tuple(frames))
