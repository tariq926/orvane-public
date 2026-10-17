"""Spending Guardrails: declared costs, hard caps from config, approval for any spend."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from fakes import FakeClock
from fakes.actions import FakeScreen, Phase1Ports
from pydantic import ValidationError

from orvane.action.manifest import ToolManifest
from orvane.action.registry import load_manifests
from orvane.action.spend import SpendDeclaration, SpendKind
from orvane.action.types import ToolInvocation
from orvane.glassbox.approvals import Approver, Factor
from orvane.glassbox.errors import ConfirmationRequiredError, SpendingCapError, SpendingError
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.spending import SpendingConfig
from orvane.kernel.events import SessionId, SubjectId
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import RiskTier

BUDGET = SpendingConfig(
    currency="USD", daily_cap_minor=500, monthly_cap_minor=2000, code_above_minor=300
)
ALL_TIERS = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
    confirm_tiers=(RiskTier.DESTRUCTIVE,),
)
LOOKUP = ToolInvocation("test.lookup", {"query": "weather"})


def _buy(amount: object) -> ToolInvocation:
    return ToolInvocation("test.buy", {"item": "book", "amount_minor": amount})


async def _granted(gateway: ActionGateway, invocation: ToolInvocation, screen: FakeScreen) -> None:
    """Approve `invocation` as the user would, typing the screen's code when the card asks."""
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(invocation, principal="user:local")
    card = caught.value.card
    assert card is not None
    code = screen.codes[-1] if card.factor is Factor.CODE else None
    await gateway.approve(card.approval, approver=Approver.TYPED, principal="u", code=code)


@pytest.fixture
def ports(tmp_path: Path) -> Phase1Ports:
    return Phase1Ports(home=tmp_path)


@pytest.fixture
async def gateway(ports: Phase1Ports, action_ledger: Ledger, clock: FakeClock) -> ActionGateway:
    return ports.gateway(action_ledger, mode=ALL_TIERS, spending=BUDGET, clock=clock, paid=True)


# What a tool declares


def test_every_shipped_tool_declares_that_it_spends_nothing() -> None:
    assert {m.spend.kind for m in load_manifests()} == {SpendKind.NONE}


@pytest.mark.parametrize(
    "spend",
    [
        {"kind": "metered"},
        {"kind": "metered", "unit_cost_minor": 5},
        {"kind": "payment", "currency": "USD"},
        {"kind": "none", "currency": "USD"},
        {"kind": "metered", "unit_cost_minor": -1, "currency": "USD"},
        {"kind": "payment", "amount_arg": "amount", "currency": "usd"},
    ],
)
def test_an_incomplete_or_contradictory_declaration_is_refused(spend: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SpendDeclaration.model_validate(spend)


def test_a_manifest_without_a_spend_declaration_is_refused() -> None:
    with pytest.raises(ValidationError):
        ToolManifest.model_validate(
            {
                "id": "a.b",
                "description": "x",
                "risk": 1,
                "reversibility": "R0",
                "postcondition": "y",
                "arguments": {},
            }
        )


# The caps


async def test_nothing_spends_with_the_shipped_zero_caps(
    ports: Phase1Ports, action_ledger: Ledger, clock: FakeClock
) -> None:
    gateway = ports.gateway(action_ledger, mode=ALL_TIERS, clock=clock, paid=True)

    with pytest.raises(SpendingCapError):
        await gateway.execute(LOOKUP, principal="user:local")


async def test_any_spend_needs_an_approval_even_at_tier_1(gateway: ActionGateway) -> None:
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(LOOKUP, principal="user:local")

    assert caught.value.card is not None
    assert caught.value.card.factor is Factor.ASK
    assert "costs 0.25 USD" in caught.value.card.consequence


async def test_a_small_payment_still_needs_the_code_since_it_cannot_be_undone(
    gateway: ActionGateway,
) -> None:
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(_buy(50), principal="user:local")

    assert caught.value.card is not None and caught.value.card.factor is Factor.CODE


async def test_a_large_spend_needs_the_code(gateway: ActionGateway, ports: Phase1Ports) -> None:
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(_buy(400), principal="user:local")

    assert caught.value.card is not None and caught.value.card.factor is Factor.CODE
    await gateway.approve(
        caught.value.card.approval,
        approver=Approver.TYPED,
        principal="u",
        code=ports.screen.codes[-1],
    )


async def test_the_daily_cap_holds_until_the_next_day(
    gateway: ActionGateway, ports: Phase1Ports, clock: FakeClock
) -> None:
    await _granted(gateway, _buy(250), ports.screen)
    await _granted(gateway, _buy(250), ports.screen)

    with pytest.raises(SpendingCapError) as caught:
        await gateway.execute(LOOKUP, principal="user:local")
    assert caught.value.period == "day"

    clock.advance(timedelta(days=1))
    await _granted(gateway, LOOKUP, ports.screen)


async def test_the_monthly_cap_holds_across_days(
    gateway: ActionGateway, ports: Phase1Ports, clock: FakeClock
) -> None:
    for _ in range(4):
        await _granted(gateway, _buy(250), ports.screen)
        await _granted(gateway, _buy(250), ports.screen)
        clock.advance(timedelta(days=1))

    with pytest.raises(SpendingCapError) as caught:
        await gateway.execute(LOOKUP, principal="user:local")
    assert caught.value.period == "month"


@pytest.mark.parametrize("amount", [None, -5, 2.5, True, "100", 10**12])
async def test_an_unreadable_amount_is_refused(gateway: ActionGateway, amount: object) -> None:
    with pytest.raises(SpendingError):
        await gateway.execute(_buy(amount), principal="user:local")


async def test_a_spend_in_another_currency_is_refused(
    ports: Phase1Ports, action_ledger: Ledger, clock: FakeClock
) -> None:
    euros = SpendingConfig(
        currency="EUR", daily_cap_minor=500, monthly_cap_minor=500, code_above_minor=500
    )
    gateway = ports.gateway(action_ledger, mode=ALL_TIERS, spending=euros, clock=clock, paid=True)

    with pytest.raises(SpendingError):
        await gateway.execute(LOOKUP, principal="user:local")


async def test_forgetting_cannot_reset_what_was_spent(
    ports: Phase1Ports, action_ledger: Ledger, clock: FakeClock
) -> None:
    gateway = ports.gateway(
        action_ledger,
        mode=ALL_TIERS,
        spending=BUDGET,
        clock=clock,
        paid=True,
        session=SessionId("ses_spend"),
    )
    await _granted(gateway, _buy(250), ports.screen)
    await _granted(gateway, _buy(250), ports.screen)
    action_ledger.forget_subject(SubjectId("ses_spend"), session=SessionId("ses_x"), actor="user")

    restarted = ports.gateway(
        action_ledger, mode=ALL_TIERS, spending=BUDGET, clock=clock, paid=True
    )
    with pytest.raises(SpendingCapError):
        await restarted.execute(LOOKUP, principal="user:local")


async def test_what_was_spent_is_recorded_on_the_action(
    gateway: ActionGateway, ports: Phase1Ports, action_ledger: Ledger
) -> None:
    await _granted(gateway, _buy(120), ports.screen)

    executed = [e for e in action_ledger.iter_events() if e.record.event.type == "action.executed"]
    assert executed[-1].record.event.meta["spent_minor"] == 120
    assert executed[-1].record.event.meta["currency"] == "USD"
