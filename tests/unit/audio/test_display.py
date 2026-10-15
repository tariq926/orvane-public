"""Showing the conversation in the terminal, safely (ADR 0015)."""

from __future__ import annotations

import io
import threading
import unicodedata

import pytest
from hypothesis import given
from hypothesis import strategies as st

from orvane_audio.display import (
    ORVANE,
    YOU,
    ConsoleWriter,
    TerminalDisplay,
    cells,
    fit_tail,
    sanitize,
)

CLEAR = "\r\x1b[2K"


class _Screen:
    """Collects what the display writes."""

    def __init__(self) -> None:
        self.writes: list[str] = []

    def __call__(self, text: str) -> None:
        self.writes.append(text)

    @property
    def text(self) -> str:
        return "".join(self.writes)


def _display(*, live: bool = True, width: int = 80) -> tuple[TerminalDisplay, _Screen]:
    screen = _Screen()
    return TerminalDisplay(screen, live=live, width=lambda: width), screen


# Sanitizing


@pytest.mark.parametrize(
    ("hostile", "shown"),
    [
        ("\x1b[2J\x1b[Hgotcha", "[2J[Hgotcha"),
        ("\x1b]0;owned\x07title", "]0;ownedtitle"),
        ("\x9b31mred", "31mred"),
        ("abc\rdef", "abc def"),
        ("one\ntwo\tthree", "one two three"),
        ("back\x08\x08space", "backspace"),
        ("rtl \u202eevil\u202c", "rtl evil"),
        ("zero\u200bwidth", "zerowidth"),
        ("line\u2028sep", "line sep"),
        ("  lots   of   space  ", "lots of space"),
        ("café 日本 📁", "café 日本 📁"),
    ],
)
def test_control_and_format_characters_never_reach_the_terminal(hostile: str, shown: str) -> None:
    assert sanitize(hostile) == shown


@given(st.text())
def test_sanitized_text_has_no_control_or_format_characters(text: str) -> None:
    clean = sanitize(text)

    assert not any(unicodedata.category(char).startswith("C") for char in clean)
    assert clean == clean.strip()
    assert "  " not in clean


# Fitting the width


def test_text_that_fits_is_kept() -> None:
    assert fit_tail("hello", 5) == "hello"


def test_long_text_keeps_its_end() -> None:
    assert fit_tail("make a folder called notes", 10) == "…led notes"


def test_wide_characters_count_twice() -> None:
    assert fit_tail("日本語の文章です", 7) == "…章です"
    assert fit_tail("日本語の文章です", 8) == "…章です"


def test_combining_marks_take_no_columns() -> None:
    assert cells("e\u0301") == 1


@given(st.text(), st.integers(min_value=2, max_value=200))
def test_fitted_text_never_exceeds_the_width(text: str, columns: int) -> None:
    fitted = fit_tail(text, columns)

    assert cells(fitted) <= columns


# Live display


def test_partials_rewrite_one_line_in_place() -> None:
    display, screen = _display()

    display.partial("make a")
    display.partial("make a folder")

    assert screen.writes == [CLEAR + YOU + "make a", CLEAR + YOU + "make a folder"]


def test_the_final_transcript_replaces_the_live_line() -> None:
    display, screen = _display()
    display.partial("make a fol")

    display.final("make a folder")

    assert screen.writes[-1] == CLEAR + YOU + "make a folder\n"


def test_an_empty_final_only_clears_the_live_line() -> None:
    display, screen = _display()
    display.partial("um")

    display.final("  ")

    assert screen.writes[-1] == CLEAR


def test_a_final_with_no_live_line_is_just_written() -> None:
    display, screen = _display()

    display.final("hello")

    assert screen.writes == [YOU + "hello\n"]


def test_reply_sentences_follow_under_one_label() -> None:
    display, screen = _display()
    display.final("make a folder")

    display.reply("Done.")
    display.reply("It is called notes.")
    display.reply("   ")

    assert screen.text == (
        YOU + "make a folder\n" + ORVANE + "Done.\n" + " " * len(ORVANE) + "It is called notes.\n"
    )


def test_a_new_turn_starts_a_new_reply_label() -> None:
    display, screen = _display()
    display.reply("First.")
    display.partial("and")
    display.final("and then")

    display.reply("Second.")

    assert screen.writes[-1] == ORVANE + "Second.\n"


def test_a_reply_arriving_over_a_live_line_clears_it_first() -> None:
    display, screen = _display()
    display.partial("wait")

    display.reply("Sure.")

    assert screen.writes[-1] == CLEAR + ORVANE + "Sure.\n"


def test_the_live_line_fits_the_terminal_keeping_the_latest_words() -> None:
    display, screen = _display(width=20)

    display.partial("please make a folder called notes")

    line = screen.writes[-1].removeprefix(CLEAR)
    assert cells(line) <= 19
    assert line.endswith("called notes")


def test_hostile_text_is_sanitized_everywhere() -> None:
    display, screen = _display()

    display.partial("\x1b[2Jpartial")
    display.final("\x1b[2Jfinal")
    display.reply("\x1b]52;c;ZXZpbA==\x07reply")

    assert "\x1b[2J" not in screen.text
    assert "\x07" not in screen.text
    assert screen.text.count("\x1b") == screen.text.count(CLEAR)


def test_without_a_terminal_only_finished_lines_are_written() -> None:
    display, screen = _display(live=False)

    display.partial("make a")
    display.final("make a folder")
    display.reply("Done.")

    assert screen.writes == [YOU + "make a folder\n", ORVANE + "Done.\n"]


# Writing from a thread


def test_the_console_writer_writes_everything_in_order() -> None:
    stream = io.StringIO()

    with ConsoleWriter(stream) as writer:
        for index in range(50):
            writer.write(f"{index},")

    assert stream.getvalue() == "".join(f"{index}," for index in range(50))


class _StuckStream(io.StringIO):
    """A terminal that stops accepting output until released."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def write(self, text: str) -> int:
        self.entered.set()
        self.release.wait(5)
        return super().write(text)


def test_a_stuck_terminal_never_blocks_the_caller_and_overflow_is_dropped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stream = _StuckStream()

    with ConsoleWriter(stream, limit=2) as writer:
        writer.write("first")
        assert stream.entered.wait(5)
        for index in range(10):
            writer.write(f"more{index}")
        stream.release.set()

    assert "audio.console_behind" in caplog.text
    assert caplog.text.count("audio.console_behind") == 1
    assert stream.getvalue().startswith("first")


class _BrokenStream(io.StringIO):
    def write(self, text: str) -> int:
        raise OSError("terminal gone")


def test_a_failing_terminal_is_logged_once_and_later_writes_are_discarded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with ConsoleWriter(_BrokenStream()) as writer:
        writer.write("one")
        writer.write("two")

    assert caplog.text.count("audio.console_failed") == 1
    assert "terminal gone" not in caplog.text


def test_leaving_gives_up_on_a_terminal_that_never_drains(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("orvane_audio.display.WRITER_STOP_TIMEOUT_S", 0.05)
    stream = _StuckStream()

    with ConsoleWriter(stream, limit=1) as writer:
        writer.write("first")
        assert stream.entered.wait(5)
        writer.write("queued")

    stream.release.set()
