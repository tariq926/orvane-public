"""Admission: arguments that could never run are refused before anything else, a card included."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from fakes.actions import Phase1Ports

from orvane.action.errors import InvalidArgumentsError, NotOpenedByOrvaneError
from orvane.action.registry import ToolRegistry, load_manifests
from orvane.action.types import Args, ToolInvocation
from orvane.glassbox.modes import ModeDefinition
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import RiskTier

CONFIRMING = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
    confirm_tiers=(RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
)

ADMITTED: list[tuple[str, Args]] = [
    ("files.create_folder", {"path": "Projects"}),
    ("files.create_folder", {"path": "Projects/2026"}),
    ("files.remove_empty_folder", {"path": "Projects"}),
    ("files.move", {"source": "a.txt", "destination": "Archive/a.txt"}),
    ("files.delete", {"path": "a.txt"}),
    ("files.delete", {"path": "Old/b.txt"}),
    ("system.set_volume", {"level": 40}),
    ("apps.open", {"app_id": "firefox"}),
    ("apps.open", {"app_id": "VLC media player"}),
    ("notes.create", {"title": "t", "body": "b"}),
    ("system.type_text", {"text": "hello"}),
]

REFUSED: list[tuple[str, Args]] = [
    ("files.delete", {"path": "."}),
    ("files.delete", {"path": "~"}),
    ("files.delete", {"path": "Old/.."}),
    ("files.delete", {"path": "../outside.txt"}),
    ("files.delete", {"path": "/etc/passwd"}),
    ("files.delete", {"path": "a.txt", "force": True}),
    ("files.move", {"source": "../outside.txt", "destination": "x"}),
    ("files.move", {"source": "a.txt", "destination": "/srv/a.txt"}),
    ("files.create_folder", {"path": "/etc/orvane"}),
    ("files.create_folder", {"path": "x" * 5000}),
    ("files.remove_empty_folder", {"path": "../.."}),
    ("system.set_volume", {"level": 400}),
    ("system.set_volume", {"level": 10, "delta": 5}),
    ("apps.open", {"app_id": "../../bin/sh"}),
    ("apps.open", {"app_id": "vlc; rm -rf ~"}),
    ("apps.close", {"app_id": "vlc; rm -rf ~"}),
    ("apps.open", {"app_id": " leading space"}),
    ("notes.create", {"title": "", "body": "b"}),
    ("system.type_text", {"text": ""}),
]


@pytest.mark.parametrize(("tool", "args"), ADMITTED)
async def test_runnable_arguments_are_admitted(tool: str, args: Args, tmp_path: Path) -> None:
    registry = Phase1Ports(home=tmp_path).registry()

    await registry.admit(ToolInvocation(tool, args))


@pytest.mark.parametrize(("tool", "args"), REFUSED)
async def test_arguments_that_could_never_run_are_refused(
    tool: str, args: Args, tmp_path: Path
) -> None:
    registry = Phase1Ports(home=tmp_path).registry()

    with pytest.raises(InvalidArgumentsError):
        await registry.admit(ToolInvocation(tool, args))


async def test_admission_touches_nothing(tmp_path: Path) -> None:
    ports = Phase1Ports(home=tmp_path)
    (tmp_path / "a.txt").write_text("a")

    for tool, args in ADMITTED:
        await ports.registry().admit(ToolInvocation(tool, args))

    assert await asyncio.to_thread(os.listdir, tmp_path) == ["a.txt"]
    assert ports.volume.level == 50


def test_a_tool_without_an_admission_check_cannot_be_registered(tmp_path: Path) -> None:
    base = Phase1Ports(home=tmp_path).registry()
    manifests = load_manifests()
    ids = [m.id for m in manifests]

    with pytest.raises(ValueError, match="admissions missing"):
        ToolRegistry(
            manifests,
            {i: base.handler(i) for i in ids},
            {i: base.postcondition(i) for i in ids},
            {i: base.admission(i) for i in ids if i != "files.delete"},
        )


async def test_an_impossible_delete_is_refused_without_a_card(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    ports = Phase1Ports(home=tmp_path)
    gateway = ports.gateway(action_ledger, mode=CONFIRMING)

    with pytest.raises(InvalidArgumentsError):
        await gateway.execute(
            ToolInvocation("files.delete", {"path": "../outside.txt"}), principal="u"
        )

    assert gateway.approvals.cards() == ()
    assert ports.screen.codes == []
    assert all(e.record.event.type != "approval.requested" for e in action_ledger.iter_events())


async def test_closing_an_app_orvane_did_not_open_is_refused_for_that_reason(
    tmp_path: Path,
) -> None:
    registry = Phase1Ports(home=tmp_path).registry()

    # Its own reason, not "the arguments could never run": the user is told why.
    with pytest.raises(NotOpenedByOrvaneError):
        await registry.admit(ToolInvocation("apps.close", {"app_id": "vlc"}))
