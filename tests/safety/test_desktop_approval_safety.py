"""A click in Orvane's approval window grants like a typed yes, and no more (ADR 0034).

It is a deliberate act at the computer, so it may stand in for typing "yes". It never stands in
for the strong factor: a tier 3 action clicked still needs the system password, and runs only
if it is confirmed. A spoken yes is still refused, and never opens the password dialog.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes.actions import FakeSystemPassword, Phase1Ports

from orvane.action.types import ToolInvocation
from orvane.glassbox.approvals import APPROVAL_DECIDED_EVENT_TYPE, Approver
from orvane.glassbox.errors import (
    ConfirmationRequiredError,
    SystemAuthenticationFailedError,
    TypedApprovalRequiredError,
)
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.modes import ModeDefinition
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import RiskTier

CONFIRMING = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
    confirm_tiers=(RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
)
MOVE = ToolInvocation("files.move", {"source": "a.txt", "destination": "b.txt"})
DELETE = ToolInvocation("files.delete", {"path": "thesis.pdf"})


async def _asked(gateway: ActionGateway, invocation: ToolInvocation) -> str:
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(invocation, principal="user:voice")
    card = caught.value.card
    assert card is not None
    return card.approval


async def test_a_click_grants_an_impactful_action_and_is_recorded_as_a_click(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    (tmp_path / "a.txt").write_text("a")
    ports = Phase1Ports(home=tmp_path)
    gateway = ports.gateway(action_ledger, mode=CONFIRMING)
    approval = await _asked(gateway, MOVE)

    await gateway.approve(approval, approver=Approver.DESKTOP, principal="user:local")

    assert (tmp_path / "b.txt").read_text() == "a"
    decided = [
        e.record.event.meta
        for e in action_ledger.iter_events()
        if e.record.event.type == APPROVAL_DECIDED_EVENT_TYPE
    ]
    assert decided[-1]["outcome"] == "approved"
    assert decided[-1]["approver"] == "desktop"


async def test_a_clicked_destructive_action_still_needs_the_system_password(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    (tmp_path / "thesis.pdf").write_text("years of work")
    password = FakeSystemPassword(answers=[False, True])
    ports = Phase1Ports(home=tmp_path)
    gateway = ports.gateway(action_ledger, mode=CONFIRMING, system_password=password)
    approval = await _asked(gateway, DELETE)

    with pytest.raises(SystemAuthenticationFailedError):
        await gateway.approve(approval, approver=Approver.DESKTOP, principal="user:local")
    assert (tmp_path / "thesis.pdf").exists()

    await gateway.approve(approval, approver=Approver.DESKTOP, principal="user:local")

    assert len(password.asked) == 2
    assert not (tmp_path / "thesis.pdf").exists()  # held in the Outbox, as a confirmed delete is


async def test_a_spoken_yes_is_refused_and_never_opens_the_password_dialog(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    (tmp_path / "thesis.pdf").write_text("years of work")
    password = FakeSystemPassword()
    ports = Phase1Ports(home=tmp_path)
    gateway = ports.gateway(action_ledger, mode=CONFIRMING, system_password=password)
    approval = await _asked(gateway, DELETE)

    with pytest.raises(TypedApprovalRequiredError):
        await gateway.approve(approval, approver=Approver.VOICE, principal="user:voice")

    assert password.asked == []
    assert (tmp_path / "thesis.pdf").exists()
