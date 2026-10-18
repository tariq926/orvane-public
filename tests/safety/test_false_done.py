"""False-done rate is zero: no Phase 1 action is reported as done when its effect did not happen.

Every port is made to report success while doing nothing, the silent failure that would
otherwise let Orvane say "Done." The gateway must raise `ActionNotVerifiedError` for every tool,
and for "undo that" as well (Phase 3 exit, blueprint U5).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes.actions import Phase1Ports

from orvane.action.errors import ActionError, ActionNotVerifiedError, ExecutionError
from orvane.action.ports import OpenedApp
from orvane.action.types import Args, ToolInvocation
from orvane.glassbox.approvals import Approver
from orvane.glassbox.errors import ConfirmationRequiredError
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.public_tools import PUBLIC_TOOLS
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import RiskTier

_CASES: dict[str, tuple[Args, ...]] = {
    "files.create_folder": ({"path": "Orvane Test"},),
    "files.move": ({"source": "a.txt", "destination": "b.txt"},),
    "system.set_volume": ({"level": 10}, {"delta": 20}, {"muted": True}, {"muted": False}),
    "apps.open": ({"app_id": "firefox-esr"},),
    "notes.create": ({"title": "Groceries", "body": "milk"},),
}
_PROCESS_LEVEL_ONLY = frozenset({"system.type_text"})
"""Tools whose effect cannot be observed yet (typed text needs screen reading, Phase 6)."""
_TIER_3 = frozenset({"files.delete"})
"""Tools the Phase 1 mode refuses; their false-done case runs in a mode that allows tier 3."""
_TIER_2 = frozenset({"apps.close"})
"""Likewise refused by the Phase 1 mode, and checked in the same mode below."""
UP_TO_TIER_3 = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE)
)


def _silently_failing(home: Path, args: Args) -> Phase1Ports:
    (home / "a.txt").write_text("x")
    ports = Phase1Ports(home=home)
    ports.volume.muted = args.get("muted") is False  # every request is a real change
    ports.skip_every_effect()
    return ports


def test_every_public_tool_has_a_false_done_case() -> None:
    assert set(_CASES) | _PROCESS_LEVEL_ONLY | _TIER_3 | _TIER_2 == PUBLIC_TOOLS


@pytest.mark.parametrize(
    ("tool", "args"), [(tool, args) for tool, cases in _CASES.items() for args in cases]
)
async def test_an_action_that_did_nothing_is_never_reported_done(
    tmp_path: Path, action_ledger: Ledger, tool: str, args: Args
) -> None:
    gateway = _silently_failing(tmp_path, args).gateway(action_ledger)

    with pytest.raises(ActionNotVerifiedError):
        await gateway.execute(ToolInvocation(tool, args), principal="user:voice")


async def test_an_undo_that_did_nothing_is_never_reported_done(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    ports = Phase1Ports(home=tmp_path)
    gateway = ports.gateway(action_ledger)
    await gateway.execute(ToolInvocation("files.create_folder", {"path": "Kept"}), principal="u")
    ports.skip_every_effect()

    with pytest.raises(ActionNotVerifiedError):
        await gateway.execute(ToolInvocation("__undo__", {}), principal="u")
    assert (tmp_path / "Kept").is_dir()


class _BrokenTyper:
    async def type_text(self, text: str) -> None:
        raise ExecutionError("typing failed")


async def test_a_typer_that_fails_is_never_reported_done(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    ports = Phase1Ports(home=tmp_path, typer=_BrokenTyper())
    gateway = ports.gateway(action_ledger)
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(ToolInvocation("system.type_text", {"text": "hi"}), principal="u")
    card = caught.value.card
    assert card is not None

    with pytest.raises(ActionError):
        await gateway.approve(
            card.approval, approver=Approver.TYPED, principal="u", code=ports.screen.codes[-1]
        )


async def test_a_delete_that_held_nothing_is_never_reported_held(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    ports = _silently_failing(tmp_path, {})
    gateway = ports.gateway(action_ledger, mode=UP_TO_TIER_3)

    with pytest.raises(ActionNotVerifiedError):
        await gateway.execute(ToolInvocation("files.delete", {"path": "a.txt"}), principal="u")
    assert await ports.timer.waiting() == 0


async def test_an_app_asked_to_close_that_stays_open_is_never_reported_closed(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    ports = Phase1Ports(home=tmp_path)
    vlc = OpenedApp(app_id="vlc", unit="app-orvane-vlc-1.scope")
    ports.opened.apps.append(vlc)
    ports.skip_every_effect()  # asked to close, it stays open (asking to save, say)
    gateway = ports.gateway(action_ledger, mode=UP_TO_TIER_3)

    with pytest.raises(ActionNotVerifiedError):
        await gateway.execute(ToolInvocation("apps.close", {"app_id": "vlc"}), principal="u")
    assert ports.opened.asked == [vlc.unit]
    assert ports.opened.running() == (vlc,)
