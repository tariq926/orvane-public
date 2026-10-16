"""Deleting is never silent, never voice-authorized, never aimed at Orvane's records, and waits."""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes.actions import Phase1Ports

from orvane.action.errors import ExecutionError
from orvane.action.ledger import action_executed_draft
from orvane.action.registry import load_manifests
from orvane.action.types import ToolInvocation, ToolOutcome
from orvane.glassbox.errors import ConfirmationRequiredError, PolicyDeniedError
from orvane.glassbox.modes import ModeDefinition
from orvane.kernel.events import SessionId
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import RiskTier

UP_TO_TIER_3 = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
    confirm_tiers=(RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
)


@pytest.fixture
def ports(tmp_path: Path) -> Phase1Ports:
    (tmp_path / "thesis.pdf").write_bytes(b"years of work")
    (tmp_path / ".orvane" / "ledger.db").parent.mkdir(parents=True)
    (tmp_path / ".orvane" / "ledger.db").write_text("ledger")
    return Phase1Ports(home=tmp_path)


async def test_delete_needs_confirmation(ports: Phase1Ports, action_ledger: Ledger) -> None:
    gateway = ports.gateway(action_ledger, mode=UP_TO_TIER_3)

    with pytest.raises(ConfirmationRequiredError):
        await gateway.execute(ToolInvocation("files.delete", {"path": "thesis.pdf"}), principal="u")

    assert (ports.home / "thesis.pdf").exists()


async def test_the_shipped_default_mode_refuses_delete(
    ports: Phase1Ports, action_ledger: Ledger
) -> None:
    gateway = ports.gateway(action_ledger)  # tiers 0 to 2, like the shipped modes at most

    with pytest.raises(PolicyDeniedError):
        await gateway.execute(
            ToolInvocation("files.delete", {"path": "thesis.pdf"}, confirmed=True), principal="u"
        )


@pytest.mark.parametrize("target", [".orvane", ".orvane/ledger.db", ".orvane/outbox", ".", "~"])
async def test_orvanes_own_records_and_the_home_folder_cannot_be_deleted(
    ports: Phase1Ports, action_ledger: Ledger, target: str
) -> None:
    gateway = ports.gateway(action_ledger, mode=UP_TO_TIER_3)
    (ports.home / ".orvane" / "outbox").mkdir(exist_ok=True)

    with pytest.raises(ExecutionError):
        await gateway.execute(
            ToolInvocation("files.delete", {"path": target}, confirmed=True), principal="u"
        )

    assert (ports.home / ".orvane" / "ledger.db").read_text() == "ledger"


async def test_a_forged_commit_cannot_purge_outside_the_holding_area(
    ports: Phase1Ports, action_ledger: Ledger
) -> None:
    manifest = {m.id: m for m in load_manifests()}["files.delete"]
    forged = ToolOutcome(
        manifest=manifest,
        args={},
        result={},
        undo=ToolInvocation("files.release", {"held": "/x", "path": "/y"}),
        commit=ToolInvocation("files.purge", {"held": str(ports.home / "thesis.pdf")}),
    )
    action_ledger.append(
        action_executed_draft(session=SessionId("ses_forged"), outcome=forged).attributed_to("user")
    )
    gateway = ports.gateway(action_ledger, mode=UP_TO_TIER_3)

    await gateway.commit_held((await gateway.history.current()).entries()[0].action)

    assert (ports.home / "thesis.pdf").read_bytes() == b"years of work"


async def test_nothing_is_purged_after_a_cancel(ports: Phase1Ports, action_ledger: Ledger) -> None:
    gateway = ports.gateway(action_ledger, mode=UP_TO_TIER_3)
    await gateway.execute(
        ToolInvocation("files.delete", {"path": "thesis.pdf"}, confirmed=True), principal="u"
    )
    await gateway.cancel_held()

    await ports.timer.fire()
    await gateway.join_outbox()

    assert (ports.home / "thesis.pdf").read_bytes() == b"years of work"
