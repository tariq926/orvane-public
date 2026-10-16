"""Undo cannot destroy files, skip a second factor, or bring back what was forgotten."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from fakes.actions import Phase1Ports, retier

from orvane.action.adapters import FreedesktopTrash, LocalNotesStore
from orvane.action.errors import ExecutionError, NothingToUndoError
from orvane.action.ledger import action_executed_draft
from orvane.action.registry import load_manifests
from orvane.action.types import ToolInvocation, ToolOutcome
from orvane.glassbox.errors import ConfirmationRequiredError
from orvane.glassbox.modes import ModeDefinition
from orvane.kernel.events import SessionId, SubjectId
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import RiskTier

UNDO = ToolInvocation("__undo__", {})
CONFIRMING = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
    confirm_tiers=(RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
)


async def test_a_forged_note_undo_cannot_trash_a_file_outside_the_notes_folder(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    precious = tmp_path / "thesis.pdf"
    precious.write_bytes(b"years of work")
    ports = Phase1Ports(home=tmp_path)
    ports.notes = LocalNotesStore(  # the real store, which guards its folder
        tmp_path / "Notes",
        trash=FreedesktopTrash(tmp_path / "Trash", now=lambda: datetime(2026, 1, 1)),  # noqa: DTZ001 - Trash dates are local
    )
    (tmp_path / "Notes").mkdir()
    manifest = {m.id: m for m in load_manifests()}["notes.create"]
    forged_undo = ToolInvocation("notes.trash", {"path": str(precious)})
    action_ledger.append(
        action_executed_draft(
            session=SessionId("ses_forged"),
            outcome=ToolOutcome(manifest=manifest, args={}, result={}, undo=forged_undo),
        ).attributed_to("user")
    )

    with pytest.raises(ExecutionError):
        await ports.gateway(action_ledger).execute(UNDO, principal="user:voice")

    assert precious.read_bytes() == b"years of work"


async def test_undoing_by_id_still_needs_a_second_factor_at_tier_3(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    ports = Phase1Ports(home=tmp_path)
    gateway = ports.gateway(
        action_ledger,
        mode=CONFIRMING,
        retier=retier("files.remove_empty_folder", RiskTier.DESTRUCTIVE),
    )
    await gateway.execute(ToolInvocation("files.create_folder", {"path": "Kept"}), principal="u")
    action = (await gateway.history.current()).entries()[0].action

    with pytest.raises(ConfirmationRequiredError):
        await gateway.execute(ToolInvocation("__undo__", {"action": action}), principal="u")

    assert (tmp_path / "Kept").is_dir()


async def test_a_forgotten_action_cannot_be_undone(tmp_path: Path, action_ledger: Ledger) -> None:
    ports = Phase1Ports(home=tmp_path)
    gateway = ports.gateway(action_ledger, session=SessionId("ses_private"))
    await gateway.execute(ToolInvocation("files.create_folder", {"path": "Kept"}), principal="u")

    action_ledger.forget_subject(SubjectId("ses_private"), session=SessionId("ses_x"), actor="user")

    with pytest.raises(NothingToUndoError):
        await gateway.execute(UNDO, principal="u")
    assert (tmp_path / "Kept").is_dir()
