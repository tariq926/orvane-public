"""The kill switch: stop refuses what was asked before it and empties the Outbox; panic adds
safe mode, which only a typed resume lifts and which survives a restart."""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes.actions import Phase1Ports

from orvane.action.types import ToolInvocation
from orvane.glassbox.errors import TokenMismatchError
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.safety import (
    SAFETY_PANIC_EVENT_TYPE,
    SAFETY_RESUME_EVENT_TYPE,
    SAFETY_STOP_EVENT_TYPE,
    KillSwitch,
    SafeModeError,
    SafetyError,
    StoppedError,
    StopReport,
    StopSource,
    safety_draft,
)
from orvane.kernel.bus import EventBus
from orvane.kernel.events import SessionId
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import RiskTier
from orvane.kernel.writer import EventWriter

UP_TO_TIER_3 = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE)
)
CREATE = ToolInvocation("files.create_folder", {"path": "Plans"})
DELETE = ToolInvocation("files.delete", {"path": "report.txt"})
UNDO = ToolInvocation("__undo__", {})


@pytest.fixture
def ports(tmp_path: Path) -> Phase1Ports:
    (tmp_path / "report.txt").write_text("draft")
    return Phase1Ports(home=tmp_path)


@pytest.fixture
async def gateway(ports: Phase1Ports, action_ledger: Ledger) -> ActionGateway:
    return ports.gateway(action_ledger, mode=UP_TO_TIER_3)


def _switch(gateway: ActionGateway, ledger: Ledger) -> KillSwitch:
    return KillSwitch(
        gateway,
        writer=EventWriter(EventBus(ledger), actor="user"),
        session=lambda: SessionId("ses_test"),
    )


def _types(ledger: Ledger) -> list[str]:
    return [opened.record.event.type for opened in ledger.iter_events()]


async def test_a_request_begun_before_a_stop_is_refused(
    gateway: ActionGateway, action_ledger: Ledger, tmp_path: Path
) -> None:
    since = gateway.brake.epoch
    await _switch(gateway, action_ledger).stop(StopSource.VOICE)

    with pytest.raises(StoppedError):
        await gateway.execute(CREATE, principal="user:voice", since=since)

    assert not (tmp_path / "Plans").exists()
    await gateway.execute(CREATE, principal="user:voice", since=gateway.brake.epoch)
    assert (tmp_path / "Plans").is_dir()


async def test_stop_empties_the_outbox_and_is_recorded(
    gateway: ActionGateway, action_ledger: Ledger, tmp_path: Path
) -> None:
    await gateway.execute(DELETE, principal="user:local")

    report = await _switch(gateway, action_ledger).stop(StopSource.KEY)

    assert report == StopReport(cancelled=1, safe_mode=False)
    assert (tmp_path / "report.txt").read_text() == "draft"
    assert _types(action_ledger)[-1] == SAFETY_STOP_EVENT_TYPE
    meta = list(action_ledger.iter_events())[-1].record.event.meta
    assert meta == {"source": "key", "cancelled": 1}


async def test_stop_revokes_outstanding_capability_tokens(
    gateway: ActionGateway, action_ledger: Ledger
) -> None:
    token = gateway.tokens.mint(CREATE, principal="user:local")

    await _switch(gateway, action_ledger).stop(StopSource.TYPED)

    with pytest.raises(TokenMismatchError):
        gateway.tokens.consume(CREATE, principal="user:local", token_id=token.token_id)


async def test_panic_turns_on_safe_mode_which_refuses_everything_but_undo(
    gateway: ActionGateway, action_ledger: Ledger, tmp_path: Path
) -> None:
    await gateway.execute(CREATE, principal="user:local")
    switch = _switch(gateway, action_ledger)

    report = await switch.panic(StopSource.VOICE)

    assert report.safe_mode
    with pytest.raises(SafeModeError):
        await gateway.execute(
            ToolInvocation("system.set_volume", {"level": 10}), principal="user:local"
        )
    await gateway.execute(UNDO, principal="user:local")  # undo stays open
    assert not (tmp_path / "Plans").exists()
    assert _types(action_ledger).count(SAFETY_PANIC_EVENT_TYPE) == 1


async def test_safe_mode_survives_a_restart_until_a_typed_resume(
    ports: Phase1Ports, action_ledger: Ledger
) -> None:
    before = ports.gateway(action_ledger, mode=UP_TO_TIER_3)
    await _switch(before, action_ledger).panic(StopSource.KEY)

    after = ports.gateway(action_ledger, mode=UP_TO_TIER_3)
    assert await after.brake.safe_mode()
    with pytest.raises(SafeModeError):
        await after.execute(CREATE, principal="user:local")

    await _switch(after, action_ledger).resume(StopSource.TYPED)

    assert not await after.brake.safe_mode()
    await after.execute(CREATE, principal="user:local")
    assert _types(action_ledger).count(SAFETY_RESUME_EVENT_TYPE) == 1


@pytest.mark.parametrize("source", [StopSource.VOICE, StopSource.KEY])
async def test_only_a_typed_resume_lifts_safe_mode(
    gateway: ActionGateway, action_ledger: Ledger, source: StopSource
) -> None:
    switch = _switch(gateway, action_ledger)
    await switch.panic(StopSource.TYPED)

    with pytest.raises(SafetyError):
        await switch.resume(source)

    assert await gateway.brake.safe_mode()
    assert SAFETY_RESUME_EVENT_TYPE not in _types(action_ledger)


async def test_resuming_outside_safe_mode_records_nothing(
    gateway: ActionGateway, action_ledger: Ledger
) -> None:
    await _switch(gateway, action_ledger).resume(StopSource.TYPED)

    assert SAFETY_RESUME_EVENT_TYPE not in _types(action_ledger)


async def test_listeners_hear_every_stop_with_its_source(
    gateway: ActionGateway, action_ledger: Ledger
) -> None:
    heard: list[StopSource] = []

    async def listener(source: StopSource) -> None:
        heard.append(source)

    switch = _switch(gateway, action_ledger)
    switch.add_listener(listener)
    await switch.stop(StopSource.KEY)
    await switch.panic(StopSource.VOICE)

    assert heard == [StopSource.KEY, StopSource.VOICE]


async def test_a_held_action_is_never_committed_in_safe_mode(
    gateway: ActionGateway, ports: Phase1Ports, action_ledger: Ledger, tmp_path: Path
) -> None:
    await gateway.execute(DELETE, principal="user:local")
    action = (await gateway.history.current()).entries()[0].action
    # A panic recorded by another process: this gateway's Outbox was not emptied by it.
    draft = safety_draft(
        SAFETY_PANIC_EVENT_TYPE, StopSource.TYPED, cancelled=0, session=SessionId("ses_x")
    )
    action_ledger.append(draft.attributed_to("user"))

    await gateway.commit_held(action)

    assert (tmp_path / "report.txt").read_text() == "draft"
