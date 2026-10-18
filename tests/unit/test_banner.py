"""The start-up portrait: fits the terminal, appears only on terminals, honours opt-outs."""

from __future__ import annotations

import io
import os
import re

import pytest

from orvane.common.banner import MIN_COLUMNS, MIN_ROWS, RESERVED_ROWS, render, show_banner
from orvane.common.portrait import ColorMode, Portrait

ESCAPE = re.compile(r"\x1b\[[0-9;]*m")


class _Terminal(io.StringIO):
    def __init__(self, *, tty: bool = True) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def _visible(text: str) -> list[str]:
    return ESCAPE.sub("", text).splitlines()


def test_the_closed_face_is_drawn_as_it_ships() -> None:
    size = Portrait.load().sizes[0]

    lines = _visible(render(size, color=ColorMode.TRUECOLOR))

    assert [line.rstrip() for line in lines[: size.rows]] == [
        row.rstrip() for row in size.frames[0].glyphs
    ]


def test_the_same_portrait_is_drawn_at_every_start() -> None:
    size = Portrait.load().sizes[-1]

    assert render(size, color=ColorMode.TRUECOLOR) == render(size, color=ColorMode.TRUECOLOR)


def test_it_is_drawn_centred_on_a_terminal_with_the_name_below() -> None:
    terminal = _Terminal()

    shown = show_banner(terminal, {"NO_COLOR": "1"}, size=os.terminal_size((120, 50)))

    lines = terminal.getvalue().splitlines()
    assert shown
    assert "\x1b" not in terminal.getvalue()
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
