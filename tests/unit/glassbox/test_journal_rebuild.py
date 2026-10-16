"""Undo journal rebuild from the Ledger."""

from pathlib import Path

import pytest

from orvane.action.builtins import BuiltinTools
from orvane.action.ledger import ACTION_EVENT_SPECS
from orvane.action.registry import ToolRegistry
from orvane.action.runner import ActionRunner
from orvane.action.types import ToolInvocation
from orvane.glassbox.gateway import ActionGateway, ActionJournal
from orvane.glassbox.journal_rebuild import rebuild_undo_journal
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.policy import PolicyEngine
from orvane.glassbox.tokens import TokenStore
from orvane.kernel.bus import EventBus
from orvane.kernel.events import SessionId
from orvane.kernel.registry import EventRegistry
from orvane.kernel.risk import RiskTier
from orvane.kernel.writer import EventWriter
from tests.unit.action.test_tools import FakeApps, FakeFiles, FakeFolders, FakeNotes, FakeVolume


def _gateway(
    tmp_path: Path,
    bus: EventBus,
    session: SessionId,
) -> tuple[ActionGateway, ToolRegistry, FakeFolders]:
    home = tmp_path
    folders = FakeFolders()
    volume = FakeVolume()
    builtins = BuiltinTools(folders, FakeFiles(), volume, FakeApps(), FakeNotes(), home=home)
    from orvane.action.registry import build_registry

    class _SilentTyper:
        async def type_text(self, text: str) -> None:
            return None

    registry = build_registry(builtins, typer=_SilentTyper())
    runner = ActionRunner(registry, volume)
    mode = ModeDefinition(allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL))
    gateway = ActionGateway(
        registry=registry,
        runner=runner,
        policy=PolicyEngine(),
        tokens=TokenStore(),
        mode=mode,
        journal=ActionJournal(),
        session=session,
        action_writer=EventWriter(bus, actor="user"),
    )
    return gateway, registry, folders


@pytest.mark.asyncio
async def test_rebuild_undo_journal_matches_ledger(
    open_ledger,
    tmp_path: Path,
) -> None:
    session = SessionId("ses_rebuild")
    registry = EventRegistry(ACTION_EVENT_SPECS)
    ledger = open_ledger(registry=registry)
    bus = EventBus(ledger)
    gateway, tool_registry, folders = _gateway(tmp_path, bus, session)
    target = tmp_path / "Rebuild Me"
    await gateway.execute(
        ToolInvocation("files.create_folder", {"path": "Rebuild Me"}),
        principal="test",
    )
    assert target.is_dir()
    gateway.journal = ActionJournal()
    rebuilt = rebuild_undo_journal(ledger, session, tool_registry)
    gateway.replace_journal(rebuilt)
    await gateway.execute(ToolInvocation("__undo__", {}), principal="test")
    assert not target.exists()
    assert folders.created  # folder was created then removed
