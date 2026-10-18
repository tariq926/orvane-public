"""An action that waits for approval opens Orvane's approval window, and Orvane says so."""

from __future__ import annotations

from pathlib import Path

from fakes.daemon import open_daemon_services

from orvane.cognition.backend import StreamChunk
from orvane.cognition.messages import ToolCall
from orvane.glassbox.approvals import ApprovalCard
from orvane_daemon.utterance import NeedsApproval, handle_utterance, outcome_body
from orvane_daemon.voice import spoken_reply


class _Windows:
    def __init__(self, *, opens: bool = True) -> None:
        self.offered: list[tuple[ApprovalCard, str]] = []
        self.opens = opens

    def offer(self, card: ApprovalCard, *, principal: str) -> bool:
        self.offered.append((card, principal))
        return self.opens


MOVE = ToolCall(name="files.move", arguments={"source": "a.txt", "destination": "b.txt"})


async def test_an_action_waiting_for_approval_opens_the_window(tmp_path: Path) -> None:
    daemon = open_daemon_services(tmp_path, StreamChunk("", (MOVE,)))
    (daemon.home / "a.txt").write_text("a")
    windows = _Windows()
    daemon.services.approval_windows = windows
    try:
        outcome = await handle_utterance(daemon.services, "move a to b", principal="user:voice")
    finally:
        daemon.close()

    assert isinstance(outcome, NeedsApproval)
    assert outcome.window
    ((card, principal),) = windows.offered
    assert card == outcome.card
    assert principal == "user:voice"
    assert "opened a window" in spoken_reply(outcome)
    assert outcome_body(outcome)["window"] is True
    assert (daemon.home / "a.txt").exists()  # nothing ran yet


async def test_without_a_window_the_terminal_is_used_as_before(tmp_path: Path) -> None:
    daemon = open_daemon_services(tmp_path, StreamChunk("", (MOVE,)))
    (daemon.home / "a.txt").write_text("a")
    daemon.services.approval_windows = _Windows(opens=False)
    try:
        outcome = await handle_utterance(daemon.services, "move a to b", principal="user:voice")
    finally:
        daemon.close()

    assert isinstance(outcome, NeedsApproval)
    assert not outcome.window
    assert "type orvane approve" in spoken_reply(outcome)
    assert outcome_body(outcome)["window"] is False
