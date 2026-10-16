"""The start-up portrait: fits the terminal, appears only on terminals, honours opt-outs."""

from __future__ import annotations

import io
import os
import re

import numpy as np
import pytest

from orvane.common.banner import (
    MIN_COLUMNS,
    MIN_ROWS,
    RESERVED_ROWS,
    ColorMode,
    Portrait,
    color_mode,
    render,
    show_banner,
)

ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


class _Terminal(io.StringIO):
    def __init__(self, *, tty: bool = True) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def _visible(text: str) -> list[str]:
    return ESCAPE.sub("", text).splitlines()


def test_the_shipped_portrait_loads_in_cell_proportions() -> None:
    grid = Portrait.load().brightness

    assert grid.shape == (112, 160)
    assert grid.min() >= 0.0 and grid.max() == pytest.approx(1.0)


@pytest.mark.parametrize(("columns", "rows"), [(80, 24), (100, 40), (200, 120), (40, 20)])
def test_the_portrait_fits_the_terminal_and_keeps_its_shape(columns: int, rows: int) -> None:
    portrait = Portrait.load()

    grid = portrait.fit(columns, rows - RESERVED_ROWS)

    assert grid.shape[1] <= columns
    assert grid.shape[0] <= rows - RESERVED_ROWS
    original = portrait.brightness.shape[1] / portrait.brightness.shape[0]
    assert grid.shape[1] / grid.shape[0] == pytest.approx(original, rel=0.08)


def test_shrinking_averages_brightness() -> None:
    portrait = Portrait(np.array([[0.0, 1.0], [1.0, 0.0]]))

    assert portrait.fit(1, 1).tolist() == [[0.5]]
    assert portrait.fit(10, 10).shape == (2, 2)  # never enlarged


def test_dark_cells_are_blank_and_bright_cells_dense() -> None:
    lines = _visible(render(np.array([[0.0, 0.05, 1.0, 1.0]]), color=ColorMode.NONE))

    assert lines[0][:2] == "  "
    assert set(lines[0][2:]) <= set("08B")


def test_the_same_portrait_is_drawn_at_every_start() -> None:
    grid = Portrait.load().fit(80, 40)

    assert render(grid, color=ColorMode.TRUECOLOR) == render(grid, color=ColorMode.TRUECOLOR)


@pytest.mark.parametrize(
    ("environ", "mode", "code"),
    [
        ({"COLORTERM": "truecolor"}, ColorMode.TRUECOLOR, "38;2;"),
        ({"COLORTERM": "24bit"}, ColorMode.TRUECOLOR, "38;2;"),
        ({}, ColorMode.PALETTE_256, "38;5;"),
        ({"COLORTERM": "truecolor", "NO_COLOR": "1"}, ColorMode.NONE, None),
    ],
)
def test_colour_follows_the_terminal(
    environ: dict[str, str], mode: ColorMode, code: str | None
) -> None:
    drawn = render(np.array([[1.0]]), color=color_mode(environ))

    assert color_mode(environ) is mode
    if code is None:
        assert "\x1b" not in drawn
    else:
        assert code in drawn


def test_the_256_colour_codes_stay_in_the_colour_cube() -> None:
    drawn = render(np.linspace(0, 1, 50).reshape(1, 50), color=ColorMode.PALETTE_256)

    cubes = [int(n) for n in re.findall(r"38;5;(\d+)", drawn)]
    assert cubes and all(16 <= n <= 231 for n in cubes)


def test_it_is_drawn_centred_on_a_terminal_with_the_name_below() -> None:
    terminal = _Terminal()

    shown = show_banner(terminal, {"NO_COLOR": "1"}, size=os.terminal_size((120, 50)))

    lines = terminal.getvalue().splitlines()
    assert shown
    assert len(lines) <= 50 - RESERVED_ROWS + 2
    assert max(len(line) for line in lines) <= 120
    assert lines[-1].strip() == "O  R  V  A  N  E"


@pytest.mark.parametrize(
    ("tty", "environ", "size"),
    [
        (False, {}, (120, 50)),
        (True, {"ORVANE_NO_BANNER": "1"}, (120, 50)),
        (True, {"TERM": "dumb"}, (120, 50)),
        (True, {}, (MIN_COLUMNS - 1, 50)),
        (True, {}, (120, MIN_ROWS - 1)),
    ],
)
def test_it_stays_out_of_logs_pipes_small_terminals_and_opt_outs(
    tty: bool, environ: dict[str, str], size: tuple[int, int]
) -> None:
    terminal = _Terminal(tty=tty)

    assert not show_banner(terminal, environ, size=os.terminal_size(size))
    assert terminal.getvalue() == ""


def test_a_terminal_whose_size_cannot_be_read_gets_no_banner() -> None:
    terminal = _Terminal()  # StringIO has no file descriptor to ask

    assert not show_banner(terminal, {})


@pytest.mark.parametrize("text", ["", "# only a comment", "2 1\n00f", "2 1\nzzzz", "1 2\n00"])
def test_a_malformed_portrait_is_refused(text: str) -> None:
    with pytest.raises(ValueError):
        Portrait.parse(text)
