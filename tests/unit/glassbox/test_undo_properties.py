"""Properties: undoing everything restores the start, and the rebuilt stack equals the live one."""

from __future__ import annotations

import asyncio
import tempfile
from contextlib import suppress
from pathlib import Path

from fakes import FakeClock, StaticMasterKeySource
from fakes.actions import Phase1Ports
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from orvane.action.errors import ExecutionError, NothingToUndoError
from orvane.action.ledger import ACTION_EVENT_SPECS
from orvane.action.types import ToolInvocation
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.undo import UndoHistory
from orvane.kernel.ledger import Ledger
from orvane.kernel.registry import EventRegistry

FOLDERS = ("f0", "f1", "f2")
FILES = ("a.txt", "b.txt", "c.txt")
UNDO = ToolInvocation("__undo__", {})

operations = st.lists(
    st.one_of(
        st.tuples(st.just("create"), st.sampled_from(FOLDERS)),
        st.tuples(st.just("move"), st.sampled_from(FILES)),
        st.tuples(st.just("volume"), st.integers(min_value=0, max_value=100)),
        st.tuples(st.just("note"), st.just("")),
        st.tuples(st.just("undo"), st.just("")),
    ),
    max_size=14,
)


def _snapshot(home: Path, ports: Phase1Ports) -> tuple[frozenset[str], int, bool]:
    paths = frozenset(
        str(path.relative_to(home)) for path in home.rglob("*") if "Trash" not in path.parts
    )
    return paths, ports.volume.get_percent(), ports.volume.is_muted()


async def _invocation(op: str, arg: object, index: int, home: Path) -> ToolInvocation | None:
    """The invocation for one generated step; None for moving the file onto itself."""
    if op == "create":
        return ToolInvocation("files.create_folder", {"path": str(arg)})
    if op == "move":
        source = next(name for name in FILES if (home / name).exists())
        if source == arg:
            return None
        return ToolInvocation("files.move", {"source": source, "destination": str(arg)})
    if op == "volume":
        return ToolInvocation("system.set_volume", {"level": int(str(arg))})
    if op == "note":
        return ToolInvocation("notes.create", {"title": f"n{index}", "body": "body"})
    return UNDO


async def _run(gateway: ActionGateway, invocation: ToolInvocation) -> None:
    # An invalid move, an existing folder or nothing left to undo changes nothing either way.
    with suppress(ExecutionError, NothingToUndoError):
        await gateway.execute(invocation, principal="user:test")


async def _undo_everything(gateway: ActionGateway) -> None:
    while (await gateway.history.current()).latest() is not None:
        await gateway.execute(UNDO, principal="user:test")


async def _check(ops: list[tuple[str, object]]) -> None:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        home = root / "home"
        home.mkdir()
        (home / "a.txt").write_text("file")
        (home / "Notes").mkdir()
        ledger = Ledger(
            root / "ledger.db",
            master_keys=StaticMasterKeySource(),
            clock=FakeClock(),
            registry=EventRegistry(ACTION_EVENT_SPECS),
        )
        try:
            ports = Phase1Ports(home=home)
            gateway = ports.gateway(ledger)
            start = _snapshot(home, ports)
            for index, (op, arg) in enumerate(ops):
                invocation = await _invocation(op, arg, index, home)
                if invocation is not None:
                    await _run(gateway, invocation)
                live = (await gateway.history.current()).entries()
                assert (await UndoHistory(ledger).current()).entries() == live
            await _undo_everything(gateway)
            assert _snapshot(home, ports) == start
        finally:
            ledger.close()


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(operations)
def test_undoing_every_action_returns_to_the_start(ops: list[tuple[str, object]]) -> None:
    asyncio.run(_check(ops))
