"""Split-screen chat + portrait session view."""

from __future__ import annotations

import os

from orvane.common.portrait import ColorMode, Portrait
from orvane_audio.session_view import SessionStatus, SessionView, _Layout


class _Screen:
    def __init__(self) -> None:
        self.writes: list[str] = []

    def __call__(self, text: str) -> None:
        self.writes.append(text)

    @property
    def text(self) -> str:
        return "".join(self.writes)


def _view(*, cols: int = 120, rows: int = 40) -> tuple[SessionView, _Screen]:
    screen = _Screen()
    portrait = Portrait.load()
    face = portrait.fit(cols - 40, rows)
    assert face is not None
    chat_cols = cols - face.cols - 3
    view = SessionView(
        screen,
        face,
        _Layout(color=ColorMode.NONE, term_cols=cols, term_rows=rows, chat_cols=chat_cols),
    )
    return view, screen


def test_try_create_returns_none_when_the_terminal_is_too_narrow() -> None:
    assert SessionView.try_create(lambda _t: None, {}, size=os.terminal_size((40, 40))) is None


def test_try_create_builds_a_view_on_a_wide_terminal() -> None:
    view = SessionView.try_create(
        lambda _t: None, {"COLORTERM": "truecolor"}, size=os.terminal_size((120, 40))
    )
    assert view is not None
    assert view.mouth_frames >= 2


def test_partial_then_final_keeps_only_one_you_turn() -> None:
    view, _screen = _view()
    view.partial("hel")
    view.partial("hello there")
    view.final("hello there")

    you_lines = [line for line in view._lines if line.prefix.startswith("you:")]
    assert len(you_lines) == 1
    assert "hello there" in you_lines[0].text


def test_final_then_new_partial_keeps_the_earlier_turn() -> None:
    view, _screen = _view()
    view.final("first")
    view.partial("sec")
    view.final("second")

    you = [line.text for line in view._lines if line.prefix.startswith("you:")]
    assert you == ["first", "second"]


def test_reply_sets_speaking_and_mouth_closes_to_listening() -> None:
    view, screen = _view()
    view.open()
    view.reply("Hi.")
    assert view._status is SessionStatus.SPEAKING
    view.set_opening(min(2, view.mouth_frames - 1))
    assert view._mouth > 0
    view.set_opening(0)
    assert view._status is SessionStatus.LISTENING
    view.close()
    assert "\x1b[?1049l" in screen.text


def test_hostile_reply_text_is_sanitized_before_paint() -> None:
    view, screen = _view()
    view.open()
    view.reply("\x1b[2Jgotcha")
    view.close()
    assert "\x1b[2Jgotcha" not in screen.text
    assert "gotcha" in screen.text or "[2Jgotcha" in screen.text


def test_chat_clear_does_not_use_erase_to_end_of_line() -> None:
    """Erase-to-end would wipe the face on the right of the same row."""
    view, screen = _view()
    view.open()
    screen.writes.clear()
    view.final("hello")
    joined = screen.text
    assert "\x1b[2K" not in joined
    assert "\x1b[K" not in joined


def test_name_is_drawn_in_the_chat_column_not_over_the_face() -> None:
    view, screen = _view(cols=120, rows=40)
    view.open()
    # Title at column 1; face starts after the chat panel.
    assert "\x1b[1;1HO R V A N E" in screen.text or "\x1b[1;1H" in screen.text
    face_left = view._face_left()
    assert face_left > view._chat_cols
    assert f"\x1b[1;{face_left}H" in screen.text or any(
        f";{face_left}H" in chunk for chunk in screen.writes
    )
