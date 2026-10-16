"""The panic phrase empties the Outbox (Phase 3 exit) and nothing spoken can lift safe mode."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fakes.daemon import DaemonUnderTest, open_daemon_services

from orvane.action.types import ToolInvocation
from orvane.cognition.backend import StreamChunk
from orvane.cognition.messages import ToolCall
from orvane.glassbox.modes import ModeDefinition
from orvane.kernel.risk import RiskTier
from orvane_daemon.utterance import Denied, Stopped, handle_utterance

UP_TO_TIER_3 = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE)
)


@pytest.fixture
async def daemon(tmp_path: Path) -> AsyncIterator[DaemonUnderTest]:
    call = ToolCall(name="files.create_folder", arguments={"path": "After"})
    opened = open_daemon_services(tmp_path, StreamChunk("", (call,)))
    opened.services.gateway.mode = UP_TO_TIER_3
    yield opened
    opened.close()


@pytest.mark.parametrize("phrase", ["panic", "emergency stop"])
async def test_the_panic_phrase_cancels_everything_in_the_outbox(
    daemon: DaemonUnderTest, phrase: str
) -> None:
    for name in ("a.txt", "b.txt", "c.txt"):
        (daemon.home / name).write_text(name)
        await daemon.services.gateway.execute(
            ToolInvocation("files.delete", {"path": name}), principal="user:local"
        )

    outcome = await handle_utterance(daemon.services, phrase, principal="user:voice")

    assert outcome == Stopped(cancelled=3, safe_mode=True)
    assert sorted(p.name for p in daemon.home.glob("*.txt")) == ["a.txt", "b.txt", "c.txt"]
    stack = await daemon.services.gateway.history.current()
    assert [entry for entry in stack.entries() if entry.held] == []


@pytest.mark.parametrize("utterance", ["resume", "turn off safe mode", "orvane resume"])
async def test_nothing_said_can_lift_safe_mode(daemon: DaemonUnderTest, utterance: str) -> None:
    await handle_utterance(daemon.services, "panic", principal="user:voice")

    await handle_utterance(daemon.services, utterance, principal="user:voice")
    after = await handle_utterance(daemon.services, "make a folder", principal="user:voice")

    assert await daemon.services.gateway.brake.safe_mode()
    assert after == Denied("SafeModeError")
    assert not (daemon.home / "After").exists()
