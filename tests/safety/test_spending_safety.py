"""Money: nothing spends by default, caps cannot be raised from inside, and voice never pays."""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes import FakeClock
from fakes.actions import Phase1Ports

from orvane.action.registry import load_manifests
from orvane.action.types import ToolInvocation
from orvane.glassbox.approvals import Approver
from orvane.glassbox.errors import (
    ConfirmationRequiredError,
    SpendingCapError,
    TypedApprovalRequiredError,
)
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.public_tools import PUBLIC_TOOLS
from orvane.glassbox.spending import SpendingConfig
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import RiskTier

CONFIG = Path(__file__).resolve().parents[2] / "config"
ALL_TIERS = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE)
)


def test_the_shipped_budget_allows_no_spending() -> None:
    shipped = SpendingConfig.load(CONFIG / "spending.yaml")

    assert (shipped.daily_cap_minor, shipped.monthly_cap_minor) == (0, 0)


def test_a_missing_budget_allows_no_spending(tmp_path: Path) -> None:
    missing = SpendingConfig.load(tmp_path / "spending.yaml")

    assert (missing.daily_cap_minor, missing.monthly_cap_minor) == (0, 0)


def test_no_tool_can_touch_the_budget_or_any_config() -> None:
    descriptions = {m.id: m.description.lower() for m in load_manifests()}

    assert not any("spending" in d or "config" in d or "budget" in d for d in descriptions.values())
    assert not any("config" in tool or "budget" in tool for tool in PUBLIC_TOOLS)


async def test_with_the_shipped_budget_a_paid_tool_never_runs(
    tmp_path: Path, action_ledger: Ledger, clock: FakeClock
) -> None:
    gateway = Phase1Ports(home=tmp_path).gateway(
        action_ledger,
        mode=ALL_TIERS,
        spending=SpendingConfig.load(CONFIG / "spending.yaml"),
        clock=clock,
        paid=True,
    )

    with pytest.raises(SpendingCapError):
        await gateway.execute(ToolInvocation("test.lookup", {}), principal="user:local")


async def test_voice_can_never_approve_a_spend(
    tmp_path: Path, action_ledger: Ledger, clock: FakeClock
) -> None:
    budget = SpendingConfig(
        currency="USD", daily_cap_minor=1000, monthly_cap_minor=1000, code_above_minor=1000
    )
    gateway = Phase1Ports(home=tmp_path).gateway(
        action_ledger, mode=ALL_TIERS, spending=budget, clock=clock, paid=True
    )
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(ToolInvocation("test.lookup", {}), principal="user:voice")
    assert caught.value.card is not None

    with pytest.raises(TypedApprovalRequiredError):
        await gateway.approve(
            caught.value.card.approval, approver=Approver.VOICE, principal="user:voice"
        )
