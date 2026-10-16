"""The Outbox: a delayable action waits, can be undone while it waits, and then commits."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest
from fakes.actions import HOLD_S, Phase1Ports

from orvane.action.errors import ActionNotVerifiedError, NotUndoableError
from orvane.action.types import ToolEffect, ToolInvocation
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.modes import ModeDefinition
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import Reversibility, RiskTier

UP_TO_TIER_3 = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
    confirm_tiers=(RiskTier.DESTRUCTIVE,),
)
UNDO = ToolInvocation("__undo__", {})


def _delete(path: str) -> ToolInvocation:
    return ToolInvocation("files.delete", {"path": path}, confirmed=True)


@pytest.fixture
def ports(tmp_path: Path) -> Phase1Ports:
    (tmp_path / "report.txt").write_text("draft")
    return Phase1Ports(home=tmp_path)


@pytest.fixture
async def gateway(ports: Phase1Ports, action_ledger: Ledger) -> ActionGateway:
    return ports.gateway(action_ledger, mode=UP_TO_TIER_3)


async def _held(gateway: ActionGateway) -> list[str]:
    return [e.tool for e in (await gateway.history.current()).entries() if e.commit is not None]


async def test_a_delete_waits_in_the_outbox_then_commits(
    gateway: ActionGateway, ports: Phase1Ports, tmp_path: Path
) -> None:
    outcome = await gateway.execute(_delete("report.txt"), principal="user:local")

    held = Path(str(outcome.result["held"]))
    assert outcome.manifest.reversibility is Reversibility.DELAYABLE
    assert not (tmp_path / "report.txt").exists()
    assert await asyncio.to_thread(held.read_text) == "draft"
    assert await _held(gateway) == ["files.delete"]
    assert await ports.timer.waiting() == 1

    await ports.timer.fire()
    await gateway.join_outbox()

    assert not await asyncio.to_thread(held.exists)
    assert await _held(gateway) == []


async def test_undo_while_waiting_puts_the_very_same_file_back(
    gateway: ActionGateway, ports: Phase1Ports, tmp_path: Path
) -> None:
    inode = (tmp_path / "report.txt").stat().st_ino
    await gateway.execute(_delete("report.txt"), principal="user:local")

    await gateway.execute(UNDO, principal="user:local")
    await ports.timer.fire()
    await gateway.join_outbox()

    assert (tmp_path / "report.txt").read_text() == "draft"
    assert (tmp_path / "report.txt").stat().st_ino == inode
    assert await _held(gateway) == []


async def test_after_the_commit_the_delete_cannot_be_undone(
    gateway: ActionGateway, ports: Phase1Ports, tmp_path: Path
) -> None:
    (tmp_path / "Kept").mkdir()
    await gateway.execute(ToolInvocation("files.create_folder", {"path": "Older"}), principal="u")
    await gateway.execute(_delete("report.txt"), principal="user:local")
    await ports.timer.fire()
    await gateway.join_outbox()

    with pytest.raises(NotUndoableError) as caught:
        await gateway.execute(UNDO, principal="user:local")

    assert caught.value.reversibility is Reversibility.IRREVERSIBLE
    assert (tmp_path / "Older").is_dir()  # undo did not reach past the committed delete


async def test_a_mode_that_no_longer_allows_the_commit_cancels_it(
    gateway: ActionGateway, ports: Phase1Ports, tmp_path: Path
) -> None:
    await gateway.execute(_delete("report.txt"), principal="user:local")
    gateway.mode = ModeDefinition(allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE))

    await ports.timer.fire()
    await gateway.join_outbox()

    assert (tmp_path / "report.txt").read_text() == "draft"
    assert await _held(gateway) == []


async def test_everything_waiting_is_cancelled_when_the_daemon_starts_again(
    ports: Phase1Ports, action_ledger: Ledger, tmp_path: Path
) -> None:
    (tmp_path / "notes.txt").write_text("notes")
    before = ports.gateway(action_ledger, mode=UP_TO_TIER_3)
    await before.execute(_delete("report.txt"), principal="user:local")
    await before.execute(_delete("notes.txt"), principal="user:local")
    await before.aclose()  # the daemon stops mid-countdown

    after = ports.gateway(action_ledger, mode=UP_TO_TIER_3)
    cancelled = await after.cancel_held()

    assert cancelled == 2
    assert (tmp_path / "report.txt").read_text() == "draft"
    assert (tmp_path / "notes.txt").read_text() == "notes"
    assert await _held(after) == []


async def test_cancelling_stops_the_countdowns(
    gateway: ActionGateway, ports: Phase1Ports, tmp_path: Path
) -> None:
    await gateway.execute(_delete("report.txt"), principal="user:local")

    assert await gateway.cancel_held() == 1
    await gateway.join_outbox()

    assert await ports.timer.waiting() == 0
    assert (tmp_path / "report.txt").exists()


async def test_undo_and_commit_racing_end_in_exactly_one_outcome(
    gateway: ActionGateway, ports: Phase1Ports, tmp_path: Path
) -> None:
    await gateway.execute(_delete("report.txt"), principal="user:local")
    await ports.timer.fire()

    undo = asyncio.ensure_future(gateway.execute(UNDO, principal="user:local"))
    await gateway.join_outbox()
    try:
        await undo
        restored = True
    except NotUndoableError:
        restored = False

    assert (tmp_path / "report.txt").exists() is restored
    held_files = [p for p in (tmp_path / ".orvane" / "outbox").rglob("*") if p.is_file()]
    assert held_files == []


async def test_the_hold_time_is_what_the_gateway_was_given(gateway: ActionGateway) -> None:
    assert gateway.hold_s == HOLD_S


async def test_a_delayable_tool_without_a_commit_is_not_held(
    ports: Phase1Ports, action_ledger: Ledger, tmp_path: Path
) -> None:
    gateway = ports.gateway(action_ledger, mode=UP_TO_TIER_3)
    original = gateway.registry.handler("files.delete")

    async def no_commit(args: dict[str, object]) -> ToolEffect:
        effect = await original(args)
        return ToolEffect(effect.result, undo=effect.undo, commit=None)

    gateway.registry._handlers["files.delete"] = no_commit

    with pytest.raises(ActionNotVerifiedError):
        await gateway.execute(_delete("report.txt"), principal="user:local")

    assert (tmp_path / "report.txt").read_text() == "draft"  # rolled back, never held
    assert await ports.timer.waiting() == 0


async def test_a_commit_for_an_action_already_undone_does_nothing(
    gateway: ActionGateway, tmp_path: Path
) -> None:
    await gateway.execute(_delete("report.txt"), principal="user:local")
    action = (await gateway.history.current()).entries()[0].action
    await gateway.execute(UNDO, principal="user:local")

    await gateway.commit_held(action)

    assert (tmp_path / "report.txt").read_text() == "draft"


async def test_a_commit_that_cannot_be_confirmed_is_recorded_and_logged(
    gateway: ActionGateway,
    ports: Phase1Ports,
    action_ledger: Ledger,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await gateway.execute(_delete("report.txt"), principal="user:local")
    ports.holding.skip_effect = True  # the purge reports success but deletes nothing

    with caplog.at_level(logging.WARNING, logger="orvane.glassbox.gateway"):
        await ports.timer.fire()
        await gateway.join_outbox()

    assert '"outbox.commit_unverified"' in caplog.text
    types = [e.record.event.type for e in action_ledger.iter_events()]
    assert types[-1] == "action.unverified"
    with pytest.raises(NotUndoableError):  # it ran: it is not offered as undoable
        await gateway.execute(UNDO, principal="user:local")


async def test_a_cancel_the_mode_refuses_leaves_the_action_held(
    gateway: ActionGateway, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    await gateway.execute(_delete("report.txt"), principal="user:local")
    gateway.mode = ModeDefinition(allow_tiers=(RiskTier.OBSERVE,))

    with caplog.at_level(logging.WARNING, logger="orvane.glassbox.gateway"):
        assert await gateway.cancel_held() == 0

    assert '"outbox.cancel_failed"' in caplog.text
    assert await _held(gateway) == ["files.delete"]
    assert not (tmp_path / "report.txt").exists()


async def test_a_countdown_that_fails_is_logged_and_the_action_stays_held(
    gateway: ActionGateway, ports: Phase1Ports, caplog: pytest.LogCaptureFixture
) -> None:
    await gateway.execute(_delete("report.txt"), principal="user:local")
    del gateway.registry._manifests["files.purge"]

    with caplog.at_level(logging.WARNING, logger="orvane.glassbox.gateway"):
        await ports.timer.fire()
        await gateway.join_outbox()

    assert '"outbox.countdown_failed"' in caplog.text
    assert await _held(gateway) == ["files.delete"]
