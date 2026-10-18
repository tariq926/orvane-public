"""Orvane's approval window: the card as plain text, Decline by default, Approve only by a click."""

from __future__ import annotations

import io
import json
from collections.abc import Sequence

import pytest

from orvane_daemon.approval_window import (
    ARM_S,
    EXIT_APPROVED,
    EXIT_DECLINED,
    EXIT_UNAVAILABLE,
    Choice,
    WindowCard,
    lines_for,
    run,
)

CARD = {
    "summary": "Delete ~/thesis.pdf",
    "consequence": "It waits 30 seconds in the Outbox, then is deleted.",
    "risk": 3,
    "reversibility": "R2",
    "factor": "system",
    "expires_in_s": 120,
}


def _card(**changes: object) -> WindowCard:
    return WindowCard.model_validate({**CARD, **changes})


def test_the_window_says_what_will_happen_and_how_risky_it_is() -> None:
    shown = "\n".join(lines_for(_card()))

    assert "Delete ~/thesis.pdf" in shown
    assert "It waits 30 seconds in the Outbox" in shown
    assert "Destructive" in shown
    assert "your system password" in shown


def test_an_impactful_action_asks_no_password() -> None:
    shown = "\n".join(lines_for(_card(risk=2, factor="ask", reversibility="R1")))

    assert "Impactful" in shown
    assert "password" not in shown


def test_text_from_anywhere_is_shown_plainly() -> None:
    hostile = "Delete \x1b[31m~/a\u202e.txt\x07 <b>now</b>"

    shown = "\n".join(lines_for(_card(summary=hostile)))

    assert "\x1b" not in shown
    assert "\u202e" not in shown
    assert "\x07" not in shown
    assert "<b>now</b>" in shown  # never interpreted, only shown


@pytest.mark.parametrize(
    "document",
    [
        {**CARD, "extra": 1},
        {**CARD, "risk": "3"},
        {**CARD, "factor": "code"},  # the code is typed in the terminal, never clicked
        {**CARD, "expires_in_s": 0},
        {k: v for k, v in CARD.items() if k != "summary"},
    ],
    ids=["extra-key", "risk-as-text", "code-factor", "no-time", "no-summary"],
)
def test_a_card_the_window_cannot_show_safely_is_refused(document: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        WindowCard.model_validate(document)


class _Ui:
    def __init__(self, choice: Choice) -> None:
        self.choice = choice
        self.shown: list[tuple[Sequence[str], float, int]] = []

    def __call__(self, lines: Sequence[str], *, arm_s: float, expires_in_s: int) -> Choice:
        self.shown.append((lines, arm_s, expires_in_s))
        return self.choice


@pytest.mark.parametrize(
    ("choice", "code"),
    [
        (Choice.APPROVE, EXIT_APPROVED),
        (Choice.DECLINE, EXIT_DECLINED),
        (Choice.EXPIRED, EXIT_DECLINED),
    ],
)
def test_the_answer_is_the_exit_code(choice: Choice, code: int) -> None:
    ui = _Ui(choice)

    assert run(io.StringIO(json.dumps(CARD)), show=ui) == code
    ((_, arm_s, expires),) = ui.shown
    assert arm_s == ARM_S
    assert expires == 120


def test_a_malformed_card_shows_nothing_and_says_unavailable() -> None:
    ui = _Ui(Choice.APPROVE)

    assert run(io.StringIO("{not json"), show=ui) == EXIT_UNAVAILABLE
    assert ui.shown == []


def test_a_window_that_cannot_open_says_unavailable() -> None:
    def broken(lines: Sequence[str], *, arm_s: float, expires_in_s: int) -> Choice:
        raise RuntimeError("no display")

    assert run(io.StringIO(json.dumps(CARD)), show=broken) == EXIT_UNAVAILABLE
