"""Approval windows: one per waiting approval, answered through the gateway, closed if moot."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import pytest

from orvane.common.errors import OrvaneError
from orvane.glassbox.approvals import ApprovalCard, Approver, Factor
from orvane.glassbox.errors import NoSuchApprovalError, SystemAuthenticationFailedError
from orvane.kernel.risk import Reversibility, RiskTier
from orvane_daemon.approval_window import EXIT_APPROVED, EXIT_DECLINED, EXIT_UNAVAILABLE
from orvane_daemon.desktop_approval import ApprovalWindows

CARD = ApprovalCard(
    approval="apr_1",
    tool="files.delete",
    risk=RiskTier.DESTRUCTIVE,
    reversibility=Reversibility.DELAYABLE,
    summary="Delete ~/thesis.pdf",
    consequence="It waits 30 seconds in the Outbox, then is deleted.",
    factor=Factor.SYSTEM,
    expires_in_s=120,
)


class _Stdin:
    def __init__(self) -> None:
        self.data = b""
        self.closed = False

    def write(self, data: bytes) -> None:
        self.data += data

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _Window:
    """A window process that answers with `code`, or never answers when `code` is None."""

    def __init__(self, code: int | None) -> None:
        self.stdin = _Stdin()
        self.answer = code
        self.returncode: int | None = None
        self.killed = False

    async def wait(self) -> int:
        if self.answer is None:
            await asyncio.Event().wait()
        self.returncode = self.answer
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.answer = -9


class _Spawner:
    def __init__(self, window: _Window) -> None:
        self.window = window
        self.argv: tuple[str, ...] = ()

    async def __call__(self, *argv: str, **_kwargs: object) -> _Window:
        self.argv = argv
        return self.window


class _Approvals:
    def __init__(self) -> None:
        self.open = {CARD.approval}

    def peek(self, approval: str) -> tuple[ApprovalCard, None] | None:
        return (CARD, None) if approval in self.open else None


class _Gateway:
    def __init__(self, *, fails: OrvaneError | None = None) -> None:
        self.approvals = _Approvals()
        self.approved: list[tuple[str, Approver, str]] = []
        self.declined: list[str] = []
        self.fails = fails

    async def approve(self, approval: str, *, approver: Approver, principal: str) -> object:
        if self.fails is not None:
            raise self.fails
        self.approved.append((approval, approver, principal))
        return object()

    async def decline(self, approval: str) -> ApprovalCard:
        if approval not in self.approvals.open:
            raise NoSuchApprovalError("gone")
        self.declined.append(approval)
        return CARD


class _Notes:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def notify(self, title: str, body: str) -> None:
        self.sent.append((title, body))


def _windows(gateway: _Gateway, spawner: _Spawner, notes: _Notes) -> ApprovalWindows:
    return ApprovalWindows(
        gateway,
        notifier=notes,
        describe=lambda err: f"not done ({type(err).__name__})",
        spawn=spawner,
        python="/usr/bin/python3",
        poll_s=0.01,
    )


async def test_an_approve_click_approves_through_the_gateway_as_a_desktop_grant() -> None:
    gateway, notes = _Gateway(), _Notes()
    spawner = _Spawner(_Window(EXIT_APPROVED))
    windows = _windows(gateway, spawner, notes)

    assert windows.offer(CARD, principal="user:voice")
    await windows.settle()

    assert spawner.argv == ("/usr/bin/python3", "-m", "orvane_daemon.approval_window")
    shown = json.loads(spawner.window.stdin.data)
    assert shown["summary"] == "Delete ~/thesis.pdf"
    assert shown["factor"] == "system"
    assert spawner.window.stdin.closed
    assert gateway.approved == [("apr_1", Approver.DESKTOP, "user:voice")]
    assert notes.sent == [("Done", "Delete ~/thesis.pdf")]


async def test_declining_in_the_window_declines_the_approval() -> None:
    gateway, notes = _Gateway(), _Notes()
    windows = _windows(gateway, _Spawner(_Window(EXIT_DECLINED)), notes)

    windows.offer(CARD, principal="user:voice")
    await windows.settle()

    assert gateway.declined == ["apr_1"]
    assert gateway.approved == []


async def test_a_refused_approval_is_reported_in_the_notification() -> None:
    gateway = _Gateway(fails=SystemAuthenticationFailedError("no"))
    notes = _Notes()
    windows = _windows(gateway, _Spawner(_Window(EXIT_APPROVED)), notes)

    windows.offer(CARD, principal="user:voice")
    await windows.settle()

    assert notes.sent == [("Not done", "not done (SystemAuthenticationFailedError)")]


async def test_an_approval_answered_elsewhere_closes_its_window() -> None:
    gateway, notes = _Gateway(), _Notes()
    window = _Window(None)  # the user does not touch it
    windows = _windows(gateway, _Spawner(window), notes)

    windows.offer(CARD, principal="user:voice")
    await asyncio.sleep(0.05)
    gateway.approvals.open.clear()  # approved by typing, or it expired
    await windows.settle()

    assert window.killed
    assert gateway.approved == []
    assert gateway.declined == []


async def test_a_window_that_cannot_show_leaves_the_approval_waiting() -> None:
    gateway, notes = _Gateway(), _Notes()
    windows = _windows(gateway, _Spawner(_Window(EXIT_UNAVAILABLE)), notes)

    windows.offer(CARD, principal="user:voice")
    await windows.settle()

    assert gateway.approved == []
    assert gateway.declined == []
    assert gateway.approvals.open == {"apr_1"}


def test_a_code_approval_gets_no_window() -> None:
    windows = _windows(_Gateway(), _Spawner(_Window(EXIT_APPROVED)), _Notes())
    code_card = replace(CARD, factor=Factor.CODE)

    assert not windows.offer(code_card, principal="user:voice")


async def test_closing_cancels_every_open_window() -> None:
    window = _Window(None)
    windows = _windows(_Gateway(), _Spawner(window), _Notes())
    windows.offer(CARD, principal="user:voice")
    await asyncio.sleep(0.02)

    await windows.aclose()

    assert window.killed


@pytest.mark.parametrize("body", ["<b>bold</b> & <a href='x'>link</a>"])
async def test_notifications_show_text_not_markup(body: str) -> None:
    from orvane_daemon.desktop_approval import plain

    assert plain(body) == "&lt;b&gt;bold&lt;/b&gt; &amp; &lt;a href=&#x27;x&#x27;&gt;link&lt;/a&gt;"
