"""The daemon terminal is the only place a tier 3 code is ever shown."""

from __future__ import annotations

import io
import logging

import pytest

from orvane.glassbox.approvals import ApprovalCard, Factor
from orvane.kernel.risk import Reversibility, RiskTier
from orvane_daemon.approval_display import TerminalCodeDisplay

CARD = ApprovalCard(
    approval="apr_0123456789abcdef",
    tool="files.delete",
    risk=RiskTier.DESTRUCTIVE,
    reversibility=Reversibility.DELAYABLE,
    summary="Delete ~/thesis.pdf for good",
    consequence="It waits 10 seconds in the Outbox, where undo cancels it.",
    factor=Factor.CODE,
    expires_in_s=120,
)


class _Terminal(io.StringIO):
    def __init__(self, *, tty: bool) -> None:
        super().__init__()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def test_the_card_and_code_are_shown_on_a_terminal() -> None:
    terminal = _Terminal(tty=True)

    TerminalCodeDisplay(terminal).show(CARD, "482913")

    shown = terminal.getvalue()
    assert "Delete ~/thesis.pdf for good" in shown
    assert "Code: 482913" in shown
    assert "orvane approve apr_0123456789abcdef" in shown


def test_without_a_terminal_the_code_goes_nowhere(caplog: pytest.LogCaptureFixture) -> None:
    piped = _Terminal(tty=False)

    with caplog.at_level(logging.DEBUG):
        TerminalCodeDisplay(piped).show(CARD, "482913")

    assert piped.getvalue() == ""
    assert "482913" not in caplog.text
    assert "approval.code_unshowable" in caplog.text
