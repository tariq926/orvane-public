"""Explain-Why: why an action happened, rebuilt from the Ledger alone, never from a model."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

import pytest
from fakes.actions import Phase1Ports

from orvane.action.types import ToolInvocation
from orvane.glassbox.approvals import Approver
from orvane.glassbox.errors import ConfirmationRequiredError, NothingToExplainError
from orvane.glassbox.explain import Channel, Route, request_draft
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.modes import ModeDefinition
from orvane.kernel.events import EventId, SessionId, SubjectId
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import RiskTier

CONFIRMING = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL),
    confirm_tiers=(RiskTier.IMPACTFUL,),
)
VOLUME = ToolInvocation("system.set_volume", {"level": 40})


@pytest.fixture
def ports(tmp_path: Path) -> Phase1Ports:
    return Phase1Ports(home=tmp_path)


async def _ask(
    gateway: ActionGateway, text: str, *, channel: Channel = Channel.VOICE, route: Route
) -> EventId:
    draft = request_draft(text, channel=channel, route=route, session=gateway.session)
    return (await gateway.writer.append(draft)).event.id


def _at(ledger: Ledger, event: EventId) -> str:
    stamp = ledger.get(event).record.event.ts_us
    return f"{datetime.fromtimestamp(stamp / 1e6).astimezone():%H:%M}"


async def _latest(gateway: ActionGateway) -> EventId:
    entry = (await gateway.history.current()).latest()
    assert entry is not None
    return entry.action


async def test_a_reflex_action_is_explained_from_its_request(
    ports: Phase1Ports, action_ledger: Ledger
) -> None:
    gateway = ports.gateway(action_ledger)
    cause = await _ask(gateway, "set the volume to 40", route=Route.REFLEX)
    await gateway.execute(VOLUME, principal="user:voice", cause=cause)
    action = await _latest(gateway)

    why = await gateway.explain(action)

    assert why == (
        f'You asked "set the volume to 40" by voice at {_at(action_ledger, cause)}. '
        "Orvane recognised it directly, without a model. "
        "It did this: Set the volume to 40%. You can undo this."
    )


async def test_a_planned_and_approved_action_says_who_chose_and_who_approved(
    ports: Phase1Ports, action_ledger: Ledger, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text("a")
    gateway = ports.gateway(action_ledger, mode=CONFIRMING)
    cause = await _ask(gateway, "tidy my files", channel=Channel.TYPED, route=Route.PLANNER)
    move = ToolInvocation("files.move", {"source": "a.txt", "destination": "b.txt"})
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(move, principal="user:local", cause=cause)
    assert caught.value.card is not None
    await gateway.approve(caught.value.card.approval, approver=Approver.TYPED, principal="u")

    why = await gateway.explain(await _latest(gateway))

    assert why.startswith('You asked "tidy my files" by typing at ')
    assert "The planner model chose this action. " in why
    assert "It did this: Move ~/a.txt to ~/b.txt. You can undo this." in why
    assert re.search(r" You approved it by typing at \d\d:\d\d\.$", why)


async def test_the_latest_action_is_explained_when_none_is_named(
    ports: Phase1Ports, action_ledger: Ledger
) -> None:
    gateway = ports.gateway(action_ledger)
    cause = await _ask(gateway, "louder", route=Route.REFLEX)
    await gateway.execute(VOLUME, principal="user:voice", cause=cause)

    assert (await gateway.explain(None)).startswith('You asked "louder"')


async def test_a_forgotten_request_is_said_to_be_forgotten(
    ports: Phase1Ports, action_ledger: Ledger
) -> None:
    gateway = ports.gateway(action_ledger, session=SessionId("ses_actions"))
    draft = request_draft(
        "set the volume to 40",
        channel=Channel.VOICE,
        route=Route.REFLEX,
        session=SessionId("ses_requests"),
    )
    cause = (await gateway.writer.append(draft)).event.id
    await gateway.execute(VOLUME, principal="user:voice", cause=cause)
    action = await _latest(gateway)
    action_ledger.forget_subject(
        SubjectId("ses_requests"), session=SessionId("ses_x"), actor="user"
    )

    why = await gateway.explain(action)

    assert why.startswith("The request behind this has been forgotten. ")
    assert "It did this: Set the volume to 40%." in why


async def test_a_forgotten_action_says_only_what_ran(
    ports: Phase1Ports, action_ledger: Ledger
) -> None:
    gateway = ports.gateway(action_ledger, session=SessionId("ses_private"))
    cause = await _ask(gateway, "set the volume to 40", route=Route.REFLEX)
    await gateway.execute(VOLUME, principal="user:voice", cause=cause)
    action = [
        e.record.event.id
        for e in action_ledger.iter_events()
        if e.record.event.type == "action.executed"
    ][-1]
    action_ledger.forget_subject(SubjectId("ses_private"), session=SessionId("ses_x"), actor="user")

    why = await gateway.explain(action)

    assert why == "It ran system.set_volume, but the rest of its record has been forgotten."


async def test_an_action_without_a_recorded_request_says_so(
    ports: Phase1Ports, action_ledger: Ledger
) -> None:
    gateway = ports.gateway(action_ledger)
    await gateway.execute(VOLUME, principal="user:local")

    why = await gateway.explain(await _latest(gateway))

    assert why.startswith("No request was recorded for it. ")


async def test_a_secret_in_a_request_is_never_recorded_or_explained(
    ports: Phase1Ports, action_ledger: Ledger
) -> None:
    gateway = ports.gateway(action_ledger)
    cause = await _ask(gateway, "my password is hunter2, set the volume to 40", route=Route.REFLEX)
    await gateway.execute(VOLUME, principal="user:voice", cause=cause)

    why = await gateway.explain(await _latest(gateway))

    assert "hunter2" not in why
    assert "hunter2" not in str(action_ledger.get(cause).content)


async def test_an_undo_is_explained_as_an_undo(
    ports: Phase1Ports, action_ledger: Ledger, tmp_path: Path
) -> None:
    gateway = ports.gateway(action_ledger)
    await gateway.execute(ToolInvocation("files.create_folder", {"path": "Plans"}), principal="u")
    await gateway.execute(ToolInvocation("__undo__", {}), principal="u")
    undo = [e for e in action_ledger.iter_events() if e.record.event.meta.get("compensating")][-1]

    why = await gateway.explain(undo.record.event.id)

    assert why.startswith("It undid an earlier action. ")
    assert "Remove the empty folder ~/Plans" in why


async def test_with_nothing_done_there_is_nothing_to_explain(
    ports: Phase1Ports, action_ledger: Ledger
) -> None:
    gateway = ports.gateway(action_ledger)

    with pytest.raises(NothingToExplainError):
        await gateway.explain(None)
    with pytest.raises(NothingToExplainError):
        await gateway.explain(EventId("evt_" + "0" * 32))
