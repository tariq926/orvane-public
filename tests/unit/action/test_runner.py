"""The runner: a tool runs only between its preflight and its check, and failures stay honest."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from fakes.actions import Phase1Ports

from orvane.action.errors import ExecutionError
from orvane.action.postconditions import PendingCheck
from orvane.action.registry import ToolRegistry, load_manifests
from orvane.action.runner import ActionRunner
from orvane.action.types import Args, ToolInvocation, Unverified, Verified

CREATE = ToolInvocation("files.create_folder", {"path": "Made"})


@dataclass
class _UnreadableAfter:
    async def confirm(self, result: Mapping[str, object]) -> None:
        raise PermissionError("state cannot be read")


@dataclass
class _Postcondition:
    """Fails at `prepare` or hands back a check that cannot read the system."""

    fail_prepare: bool = False
    prepared: list[Args] = field(default_factory=list)

    async def prepare(self, args: Args) -> PendingCheck:
        self.prepared.append(args)
        if self.fail_prepare:
            raise PermissionError("preflight blocked")
        return _UnreadableAfter()


def _registry_with(ports: Phase1Ports, tool: str, postcondition: _Postcondition) -> ToolRegistry:
    base = ports.registry()
    manifests = load_manifests()
    return ToolRegistry(
        manifests,
        {m.id: base.handler(m.id) for m in manifests},
        {m.id: postcondition if m.id == tool else base.postcondition(m.id) for m in manifests},
        {m.id: base.admission(m.id) for m in manifests},
    )


async def test_a_verified_run_reports_its_outcome(tmp_path: Path) -> None:
    report = await ActionRunner(Phase1Ports(home=tmp_path).registry()).run(CREATE, principal="t")

    assert isinstance(report, Verified)
    assert report.outcome.undo is not None


async def test_a_failed_preflight_runs_nothing(tmp_path: Path) -> None:
    ports = Phase1Ports(home=tmp_path)
    registry = _registry_with(ports, CREATE.tool, _Postcondition(fail_prepare=True))

    with pytest.raises(ExecutionError):
        await ActionRunner(registry).run(CREATE, principal="t")

    assert not (tmp_path / "Made").exists()


async def test_a_check_that_cannot_read_the_system_is_unverified(tmp_path: Path) -> None:
    ports = Phase1Ports(home=tmp_path)
    registry = _registry_with(ports, CREATE.tool, _Postcondition())

    report = await ActionRunner(registry).run(CREATE, principal="t")

    assert isinstance(report, Unverified)
    assert report.check == "the postcondition could not be read"


def test_a_tool_without_a_postcondition_cannot_be_registered(tmp_path: Path) -> None:
    base = Phase1Ports(home=tmp_path).registry()
    manifests = load_manifests()
    postconditions = {m.id: base.postcondition(m.id) for m in manifests if m.id != "apps.open"}

    with pytest.raises(ValueError, match="postconditions missing"):
        ToolRegistry(
            manifests,
            {m.id: base.handler(m.id) for m in manifests},
            postconditions,
            {m.id: base.admission(m.id) for m in manifests},
        )


def test_a_postcondition_without_a_tool_cannot_be_registered(tmp_path: Path) -> None:
    base = Phase1Ports(home=tmp_path).registry()
    manifests = load_manifests()
    postconditions = {m.id: base.postcondition(m.id) for m in manifests}

    with pytest.raises(ValueError, match="postconditions without manifests"):
        ToolRegistry(
            manifests,
            {m.id: base.handler(m.id) for m in manifests},
            {**postconditions, "files.shred": _Postcondition()},
            {m.id: base.admission(m.id) for m in manifests},
        )
