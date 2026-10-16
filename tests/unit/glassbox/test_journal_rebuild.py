"""Undo journal rebuild from the Ledger."""

from pathlib import Path

import pytest
from fakes.actions import Phase1Ports

from orvane.action.errors import ActionNotVerifiedError, UndoError
from orvane.action.event_types import ACTION_UNVERIFIED_EVENT_TYPE
from orvane.action.ledger import ACTION_EVENT_SPECS
from orvane.action.types import ToolInvocation
from orvane.glassbox.gateway import ActionGateway, ActionJournal
from orvane.glassbox.journal_rebuild import rebuild_undo_journal
from orvane.kernel.bus import EventBus
from orvane.kernel.events import SessionId
from orvane.kernel.registry import EventRegistry
from orvane.kernel.writer import EventWriter


def _gateway(ports: Phase1Ports, bus: EventBus, session: SessionId) -> ActionGateway:
    return ports.gateway(session=session, action_writer=EventWriter(bus, actor="user"))


@pytest.mark.asyncio
async def test_rebuild_undo_journal_matches_ledger(
    open_ledger,
    tmp_path: Path,
) -> None:
    session = SessionId("ses_rebuild")
    registry = EventRegistry(ACTION_EVENT_SPECS)
    ledger = open_ledger(registry=registry)
    bus = EventBus(ledger)
    ports = Phase1Ports(home=tmp_path)
    gateway = _gateway(ports, bus, session)
    target = tmp_path / "Rebuild Me"
    await gateway.execute(
        ToolInvocation("files.create_folder", {"path": "Rebuild Me"}),
        principal="test",
    )
    assert target.is_dir()
    gateway.replace_journal(ActionJournal())
    rebuilt = rebuild_undo_journal(ledger, session, gateway.registry)
    gateway.replace_journal(rebuilt)
    await gateway.execute(ToolInvocation("__undo__", {}), principal="test")
    assert not target.exists()
    assert ports.folders.created  # folder was created then removed


@pytest.mark.asyncio
async def test_a_rolled_back_action_is_not_undoable_after_a_rebuild(
    open_ledger,
    tmp_path: Path,
) -> None:
    session = SessionId("ses_rolled_back")
    ledger = open_ledger(registry=EventRegistry(ACTION_EVENT_SPECS))
    bus = EventBus(ledger)
    ports = Phase1Ports(home=tmp_path)
    (tmp_path / "a.txt").write_text("x")
    gateway = _gateway(ports, bus, session)
    original_set = ports.volume.set_percent

    def set_then_drift(level: int) -> None:
        original_set(level)
        if level == 40:
            ports.volume.level = 41

    ports.volume.set_percent = set_then_drift
    with pytest.raises(ActionNotVerifiedError):
        await gateway.execute(ToolInvocation("system.set_volume", {"level": 40}), principal="t")

    gateway.replace_journal(rebuild_undo_journal(ledger, session, gateway.registry))

    with pytest.raises(UndoError):
        await gateway.execute(ToolInvocation("__undo__", {}), principal="t")
    types = [opened.record.event.type for opened in ledger.iter_events(session=session)]
    assert types.count(ACTION_UNVERIFIED_EVENT_TYPE) == 1
