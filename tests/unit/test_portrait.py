"""The portrait: validated package data, fitted to the terminal, with frames for the mouth."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from orvane.common.portrait import (
    ColorMode,
    Frame,
    Portrait,
    changes,
    color_mode,
    paint,
)

ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


def _size(cols: int, rows: int, *, lip_row: int = 1) -> dict[str, Any]:
    """A tiny valid size: closed mouth `=`; opening frames replace rows from the lip down."""
    glyphs = ["." * cols for _ in range(rows)]
    colors = ["102030" * cols for _ in range(rows)]
    mouth = [
        {
            "from_row": lip_row,
            "glyphs": [("o" * cols) for _ in range(rows - lip_row)],
            "colors": ["ffffff" * cols for _ in range(rows - lip_row)],
        }
    ]
    return {
        "cols": cols,
        "rows": rows,
        "lip_row": lip_row,
        "glyphs": glyphs,
        "colors": colors,
        "mouth": mouth,
    }


def _document(*sizes: dict[str, Any]) -> dict[str, Any]:
    return {"version": 2, "note": "test", "cell_aspect": 2.0, "sizes": list(sizes)}


def _parse(document: dict[str, Any]) -> Portrait:
    return Portrait.parse(json.dumps(document))


# The shipped portrait


def test_the_shipped_portrait_has_sizes_each_with_an_opening_mouth() -> None:
    portrait = Portrait.load()

    widths = [size.cols for size in portrait.sizes]
    assert widths == sorted(widths)
    assert len(widths) >= 3
    for size in portrait.sizes:
        assert len(size.frames) >= 5  # closed through several openings
        closed, *opened = size.frames
        # Opening the mouth changes only the lips and below; the eyes and brow never move.
        for frame in opened:
            assert frame.glyphs[: size.lip_row - 1] == closed.glyphs[: size.lip_row - 1]
            assert frame != closed


def test_the_shipped_portrait_holds_only_printable_ascii() -> None:
    for size in Portrait.load().sizes:
        for frame in size.frames:
            assert all(re.fullmatch(r"[ -~]*", row) for row in frame.glyphs)


# Fitting


def test_the_largest_size_that_fits_is_chosen() -> None:
    portrait = _parse(_document(_size(4, 3), _size(8, 5), _size(12, 7)))

    assert portrait.fit(10, 6) is portrait.sizes[1]
    assert portrait.fit(12, 7) is portrait.sizes[2]
    assert portrait.fit(3, 9) is None


# Frames and what changes between them


def test_a_mouth_frame_is_the_closed_face_with_its_lower_rows_replaced() -> None:
    size = _parse(_document(_size(3, 3, lip_row=1))).sizes[0]
    closed, opened = size.frames

    assert closed.glyphs == ("...", "...", "...")
    assert opened.glyphs == ("...", "ooo", "ooo")
    assert opened.colors[1][0] == (255, 255, 255)
    assert opened.colors[0][0] == (0x10, 0x20, 0x30)


def test_changes_cover_exactly_the_cells_that_differ() -> None:
    grey, white = (1, 1, 1), (9, 9, 9)
    before = Frame(("abcd", "abcd"), ((grey,) * 4, (grey,) * 4))
    after = Frame(("abXY", "abcd"), ((grey, grey, grey, white), (grey,) * 4))

    runs = changes(before, after)

    assert [(run.row, run.col, run.glyphs) for run in runs] == [(0, 2, "XY")]
    assert runs[0].colors == ((1, 1, 1), (9, 9, 9))
    assert changes(before, before) == ()


def test_a_colour_change_alone_is_a_change() -> None:
    before = Frame(("ab",), (((1, 1, 1), (1, 1, 1)),))
    after = Frame(("ab",), (((1, 1, 1), (2, 2, 2)),))

    assert [(run.col, run.glyphs) for run in changes(before, after)] == [(1, "b")]


# Painting


def test_painting_in_truecolour_colours_each_glyph() -> None:
    painted = paint("ab", ((10, 20, 30), (40, 50, 60)), ColorMode.TRUECOLOR)

    assert "38;2;10;20;30" in painted
    assert "38;2;40;50;60" in painted
    assert ESCAPE.sub("", painted) == "ab"


def test_neighbours_of_one_colour_share_one_escape() -> None:
    painted = paint("aaaa", ((5, 5, 5),) * 4, ColorMode.TRUECOLOR)

    assert painted.count("38;2;5;5;5") == 1


def test_256_colour_codes_stay_in_the_colour_cube() -> None:
    painted = paint("abc", ((0, 0, 0), (255, 255, 255), (95, 135, 175)), ColorMode.PALETTE_256)

    codes = [int(code) for code in re.findall(r"38;5;(\d+)", painted)]
    assert codes == [16, 231, 16 + 36 * 1 + 6 * 2 + 3]


def test_without_colour_only_the_glyphs_are_written() -> None:
    assert paint("a b", ((1, 2, 3),) * 3, ColorMode.NONE) == "a b"


@pytest.mark.parametrize(
    ("environ", "mode"),
    [
        ({"NO_COLOR": "1", "COLORTERM": "truecolor"}, ColorMode.NONE),
        ({"COLORTERM": "truecolor"}, ColorMode.TRUECOLOR),
        ({"COLORTERM": "24bit"}, ColorMode.TRUECOLOR),
        ({}, ColorMode.PALETTE_256),
    ],
)
def test_colour_follows_the_terminal(environ: dict[str, str], mode: ColorMode) -> None:
    assert color_mode(environ) is mode


# Malformed data is refused: it goes straight to the terminal


def _broken(path: str, value: object) -> dict[str, Any]:
    """A valid one-size document with the dotted `path` in its size set to `value`."""
    document = _document(_size(3, 3))
    node: Any = document["sizes"][0]
    *parents, last = path.split(".")
    for part in parents:
        node = node[int(part)] if part.isdigit() else node[part]
    node[int(last) if last.isdigit() else last] = value
    return document


@pytest.mark.parametrize(
    "document",
    [
        _broken("glyphs.0", "\x1b[2"),  # an escape sequence hidden in the art
        _broken("glyphs.0", "..\x07"),  # a control character
        _broken("glyphs.0", ".."),  # a short row
        _broken("colors.0", "zz2030" * 3),  # not hex
        _broken("colors.0", "102030" * 2),  # too few colours
        _broken("rows", 4),  # rows that do not match
        _broken("mouth.0.from_row", 3),  # an opening below the face
        _broken("mouth.0.glyphs", ["ooo"]),  # an opening with the wrong number of rows
        _broken("lip_row", 0),
        {**_document(_size(3, 3)), "version": 1},
        _document(),  # no sizes
    ],
    ids=[
        "escape",
        "control",
        "short-row",
        "bad-hex",
        "few-colours",
        "rows",
        "from-row",
        "mouth-rows",
        "lip-row",
        "old-version",
        "no-sizes",
    ],
)
def test_a_malformed_portrait_is_refused(document: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="portrait"):
        _parse(document)
