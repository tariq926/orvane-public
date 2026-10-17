"""The Reliability Ladder's first slice: a tool with a second method retries on it once (U4, U5)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes.actions import FakeApps, FakeVolume, Phase1Ports

from orvane.action.errors import ActionNotVerifiedError, ExecutionError
from orvane.action.ladder import Fallbacks
from orvane.action.types import Rollback, ToolInvocation
from orvane.kernel.ledger import Ledger

SET_40 = ToolInvocation("system.set_volume", {"level": 40})
OPEN = ToolInvocation("apps.open", {"app_id": "firefox"})


def _executed(ledger: Ledger) -> list[dict[str, object]]:
    return [
        dict(e.record.event.meta)
        for e in ledger.iter_events()
        if e.record.event.type == "action.executed"
    ]


async def test_a_method_that_cannot_act_is_retried_on_the_next(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    second = FakeVolume()
    ports = Phase1Ports(home=tmp_path, volume=FakeVolume(broken=True))
    ports.fallbacks = Fallbacks(volume=("wpctl", second))

    outcome = await ports.gateway(action_ledger).execute(SET_40, principal="u")

    assert second.level == 40
    assert outcome.method == "wpctl"
    assert [m.get("method") for m in _executed(action_ledger)] == ["wpctl"]


async def test_an_unconfirmed_method_is_rolled_back_then_retried_on_the_next(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    second = FakeVolume()
    ports = Phase1Ports(home=tmp_path, volume=FakeVolume(skip_effect=True))
    ports.fallbacks = Fallbacks(volume=("wpctl", second))

    outcome = await ports.gateway(action_ledger).execute(SET_40, principal="u")

    assert second.level == 40
    assert outcome.method == "wpctl"
    assert [(m.get("method"), m["compensating"]) for m in _executed(action_ledger)] == [
        (None, False),
        (None, True),
        ("wpctl", False),
    ]
    types = [e.record.event.type for e in action_ledger.iter_events()]
    assert types.count("action.unverified") == 1


async def test_the_retry_happens_once_and_then_the_failure_is_reported(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    ports = Phase1Ports(home=tmp_path, volume=FakeVolume(skip_effect=True))
    ports.fallbacks = Fallbacks(volume=("wpctl", FakeVolume(skip_effect=True)))

    with pytest.raises(ActionNotVerifiedError) as caught:
        await ports.gateway(action_ledger).execute(SET_40, principal="u")

    assert caught.value.rollback is Rollback.ROLLED_BACK
    assert [m.get("method") for m in _executed(action_ledger) if not m["compensating"]] == [
        None,
        "wpctl",
    ]


async def test_both_methods_failing_to_act_is_an_execution_error(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    second = FakeVolume(broken=True)
    ports = Phase1Ports(home=tmp_path, volume=FakeVolume(broken=True))
    ports.fallbacks = Fallbacks(volume=("wpctl", second))

    with pytest.raises(ExecutionError):
        await ports.gateway(action_ledger).execute(SET_40, principal="u")

    assert second.calls > 0
    assert _executed(action_ledger) == []


async def test_a_launch_that_could_not_be_confirmed_is_not_launched_again(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    ports = Phase1Ports(home=tmp_path)
    ports.apps.skip_effect = True
    second = FakeApps(ports.processes)
    ports.fallbacks = Fallbacks(apps=("gio", second))

    with pytest.raises(ActionNotVerifiedError) as caught:
        await ports.gateway(action_ledger).execute(OPEN, principal="u")

    assert caught.value.rollback is Rollback.NOT_POSSIBLE
    assert second.launched == []


async def test_a_launcher_that_cannot_start_falls_back_to_the_next(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    ports = Phase1Ports(home=tmp_path)
    ports.apps.broken = True
    second = FakeApps(ports.processes)
    ports.fallbacks = Fallbacks(apps=("gio", second))

    outcome = await ports.gateway(action_ledger).execute(OPEN, principal="u")

    assert second.launched == ["firefox"]
    assert outcome.method == "gio"


async def test_a_tool_without_a_second_method_is_not_retried(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    ports = Phase1Ports(home=tmp_path, volume=FakeVolume(broken=True))

    with pytest.raises(ExecutionError):
        await ports.gateway(action_ledger).execute(SET_40, principal="u")
