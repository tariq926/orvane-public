"""Drafts of the action plane's Ledger events: `action.executed` and `action.unverified`."""

from __future__ import annotations

from typing import Final

from pydantic import JsonValue

from orvane.action.event_types import (
    ACTION_EXECUTED_EVENT_TYPE,
    ACTION_UNVERIFIED_EVENT_TYPE,
    ActionExecutedMeta,
    ActionExecutedPayload,
    ActionUndoRecord,
    ActionUnverifiedMeta,
    ActionUnverifiedPayload,
)
from orvane.action.types import Rollback, ToolOutcome, Unverified
from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import EventDraft, EventId, SessionId
from orvane.kernel.registry import EventSpec

ACTION_EXECUTED_SPEC: Final = EventSpec(
    event_type=ACTION_EXECUTED_EVENT_TYPE,
    payload=ActionExecutedPayload,
    meta=ActionExecutedMeta,
    undo=ActionUndoRecord,
    data_classes=frozenset({DataClass.PUBLIC, DataClass.PERSONAL}),
    actors=r"^(user|system)$",
)
"""One native tool run, with optional compensating undo for R0 actions."""

ACTION_UNVERIFIED_SPEC: Final = EventSpec(
    event_type=ACTION_UNVERIFIED_EVENT_TYPE,
    payload=ActionUnverifiedPayload,
    meta=ActionUnverifiedMeta,
    data_classes=frozenset({DataClass.PUBLIC, DataClass.PERSONAL}),
    actors=r"^(user|system)$",
)
"""A tool run whose postcondition did not hold, and what was done about it (ADR 0018)."""

ACTION_EVENT_SPECS: Final = (ACTION_EXECUTED_SPEC, ACTION_UNVERIFIED_SPEC)


def action_executed_draft(
    *,
    session: SessionId,
    outcome: ToolOutcome,
    data_class: DataClass = DataClass.PERSONAL,
    compensating: bool = False,
    caused_by: EventId | None = None,
) -> EventDraft:
    """Build a draft for one tool run.

    Args:
        session: The session the run belongs to.
        outcome: What ran, what it returned, and its compensating invocation if it has one.
        data_class: Sensitivity of the arguments and result.
        compensating: Whether this run reverses an earlier action.
        caused_by: For a compensation, the event id of the action it reverses (ADR 0019).
    """
    meta = ActionExecutedMeta(
        tool=outcome.manifest.id,
        risk=outcome.manifest.risk,
        reversibility=outcome.manifest.reversibility,
        compensating=compensating,
    )
    payload = ActionExecutedPayload(
        tool=outcome.manifest.id,
        args=dict(outcome.args),
        result=outcome.result,
    )
    undo = outcome.undo
    undo_value: JsonValue = None
    if undo is not None:
        undo_value = ActionUndoRecord.from_invocation(undo.tool, dict(undo.args)).model_dump(
            mode="json"
        )
    return EventDraft(
        session=session,
        type=ACTION_EXECUTED_EVENT_TYPE,
        data_class=data_class,
        payload=payload.model_dump(mode="json"),
        meta=meta.model_dump(mode="json"),
        undo=undo_value,
        caused_by=caused_by,
    )


def action_unverified_draft(
    *,
    session: SessionId,
    report: Unverified,
    rollback: Rollback,
    compensating: bool,
    caused_by: EventId | None = None,
) -> EventDraft:
    """Build a draft recording that `report`'s action, the event `caused_by`, was not confirmed."""
    manifest = report.outcome.manifest
    meta = ActionUnverifiedMeta(
        tool=manifest.id,
        risk=manifest.risk,
        reversibility=manifest.reversibility,
        compensating=compensating,
        rollback=rollback,
    )
    payload = ActionUnverifiedPayload(tool=manifest.id, check=report.check)
    return EventDraft(
        session=session,
        type=ACTION_UNVERIFIED_EVENT_TYPE,
        data_class=DataClass.PERSONAL,
        payload=payload.model_dump(mode="json"),
        meta=meta.model_dump(mode="json"),
        caused_by=caused_by,
    )
