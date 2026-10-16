"""The undo projection: which actions can still be reversed, derived from the Ledger alone."""

from __future__ import annotations

import pytest

from orvane.action.ledger import action_executed_draft, action_unverified_draft
from orvane.action.registry import load_manifests
from orvane.action.types import Rollback, RunRole, ToolInvocation, ToolOutcome, Unverified
from orvane.glassbox.undo import UndoHistory, UndoProjection
from orvane.kernel.events import EventId, LedgerRecord, SessionId, SubjectId
from orvane.kernel.ledger import Ledger
from orvane.kernel.projections.rebuild import ProjectionRunner, View

MANIFESTS = {manifest.id: manifest for manifest in load_manifests()}
CREATE_UNDO = ToolInvocation("files.remove_empty_folder", {"path": "x"})


def _executed(
    ledger: Ledger, tool: str, *, undo: ToolInvocation | None = None, session: str = "ses_a"
) -> LedgerRecord:
    outcome = ToolOutcome(manifest=MANIFESTS[tool], args={}, result={}, undo=undo)
    draft = action_executed_draft(session=SessionId(session), outcome=outcome)
    return ledger.append(draft.attributed_to("user"))


def _compensated(ledger: Ledger, *, reverses: EventId | None) -> LedgerRecord:
    """Record a folder removal that reverses `reverses`; None writes a Phase 1 compensation."""
    outcome = ToolOutcome(
        manifest=MANIFESTS["files.remove_empty_folder"], args={}, result={}, undo=None
    )
    draft = action_executed_draft(
        session=SessionId("ses_a"), outcome=outcome, role=RunRole.UNDO, caused_by=reverses
    )
    return ledger.append(draft.attributed_to("user"))


async def _current(ledger: Ledger) -> UndoProjection:
    return await UndoHistory(ledger).current()


async def test_public_actions_are_listed_newest_first_with_or_without_undo(
    action_ledger: Ledger,
) -> None:
    created = _executed(action_ledger, "files.create_folder", undo=CREATE_UNDO)
    opened = _executed(action_ledger, "apps.open")

    entries = (await _current(action_ledger)).entries()

    assert [entry.action for entry in entries] == [opened.event.id, created.event.id]
    assert entries[0].undo is None
    assert entries[1].undo == CREATE_UNDO


async def test_a_compensation_removes_exactly_the_action_it_names(action_ledger: Ledger) -> None:
    older = _executed(action_ledger, "files.create_folder", undo=CREATE_UNDO)
    newer = _executed(action_ledger, "files.create_folder", undo=CREATE_UNDO)
    _compensated(action_ledger, reverses=older.event.id)

    assert [e.action for e in (await _current(action_ledger)).entries()] == [newer.event.id]


async def test_a_legacy_compensation_removes_the_latest_undoable_action(
    action_ledger: Ledger,
) -> None:
    # Phase 1 Ledgers have compensations without `caused_by`: they reversed the latest undo.
    created = _executed(action_ledger, "files.create_folder", undo=CREATE_UNDO)
    opened = _executed(action_ledger, "apps.open")
    _compensated(action_ledger, reverses=None)

    assert [e.action for e in (await _current(action_ledger)).entries()] == [opened.event.id]
    assert created.event.id not in {e.action for e in (await _current(action_ledger)).entries()}


async def test_a_compensation_for_an_unknown_action_changes_nothing(
    action_ledger: Ledger,
) -> None:
    kept = _executed(action_ledger, "files.create_folder", undo=CREATE_UNDO)
    _compensated(action_ledger, reverses=EventId("evt_" + "0" * 32))

    assert [e.action for e in (await _current(action_ledger)).entries()] == [kept.event.id]


async def test_internal_tools_and_other_events_are_not_undoable(action_ledger: Ledger) -> None:
    _executed(action_ledger, "files.remove_empty_folder")
    outcome = ToolOutcome(manifest=MANIFESTS["apps.open"], args={}, result={}, undo=None)
    unverified = action_unverified_draft(
        session=SessionId("ses_a"),
        report=Unverified(outcome, check="the application is not running"),
        rollback=Rollback.NOT_POSSIBLE,
        compensating=False,
    )
    action_ledger.append(unverified.attributed_to("user"))

    assert (await _current(action_ledger)).entries() == ()


async def test_actions_from_every_session_are_undoable(action_ledger: Ledger) -> None:
    first = _executed(action_ledger, "files.create_folder", undo=CREATE_UNDO, session="ses_a")
    second = _executed(action_ledger, "files.create_folder", undo=CREATE_UNDO, session="ses_b")

    projection = await _current(action_ledger)

    assert projection.latest() == projection.find(second.event.id)
    assert projection.find(first.event.id) is not None


async def test_a_forgotten_action_can_no_longer_be_undone(action_ledger: Ledger) -> None:
    _executed(action_ledger, "files.create_folder", undo=CREATE_UNDO, session="ses_gone")
    kept = _executed(action_ledger, "files.create_folder", undo=CREATE_UNDO, session="ses_kept")
    history = UndoHistory(action_ledger)
    assert len((await history.current()).entries()) == 2

    action_ledger.forget_subject(SubjectId("ses_gone"), session=SessionId("ses_x"), actor="user")

    assert [e.action for e in (await history.current()).entries()] == [kept.event.id]


async def test_the_stack_keeps_only_the_most_recent_entries(action_ledger: Ledger) -> None:
    records = [_executed(action_ledger, "files.create_folder", undo=CREATE_UNDO) for _ in range(4)]
    view = View(lambda: UndoProjection(max_entries=3))
    await ProjectionRunner(action_ledger, [view]).rebuild()

    assert [e.action for e in view.current.entries()] == [r.event.id for r in records[:0:-1]]


def test_the_stack_must_hold_at_least_one_entry() -> None:
    with pytest.raises(ValueError, match="at least one"):
        UndoProjection(max_entries=0)
