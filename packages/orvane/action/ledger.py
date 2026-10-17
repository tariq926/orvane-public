"""Drafts of the action plane's Ledger events: `action.executed` and `action.unverified`."""

from __future__ import annotations

from typing import Final

from pydantic import JsonValue

from orvane.action.event_types import (
    ACTION_EXECUTED_EVENT_TYPE,
    ACTION_UNVERIFIED_EVENT_TYPE,
    ActionExecutedMeta,
    ActionExecutedPayload,
    ActionUnverifiedMeta,
    ActionUnverifiedPayload,
    InvocationRecord,
)
from orvane.action.spend import spend_amount
from orvane.action.types import Rollback, RunRole, ToolOutcome, Unverified
from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import EventDraft, EventId, SessionId
from orvane.kernel.registry import EventSpec

ACTION_EXECUTED_SPEC: Final = EventSpec(
    event_type=ACTION_EXECUTED_EVENT_TYPE,
    payload=ActionExecutedPayload,
    meta=ActionExecutedMeta,
    undo=InvocationRecord,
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
    role: RunRole = RunRole.ACTION,
    caused_by: EventId | None = None,
    data_class: DataClass = DataClass.PERSONAL,
) -> EventDraft:
    """Build a draft for one tool run.

    Args:
        session: The session the run belongs to.
        outcome: What ran, what it returned, its undo and, if it is held, its commit.
        role: Why it ran.
        caused_by: For an undo or a commit, the event id of the action it reverses or finishes
            (ADR 0019, ADR 0020).
        data_class: Sensitivity of the arguments and result.
    """
    spent = spend_amount(outcome.manifest.spend, outcome.args) if role is RunRole.ACTION else 0
    meta = ActionExecutedMeta(
        tool=outcome.manifest.id,
        risk=outcome.manifest.risk,
        reversibility=outcome.manifest.reversibility,
        compensating=role is RunRole.UNDO,
        commits=role is RunRole.COMMIT,
        spent_minor=spent,
        currency=outcome.manifest.spend.currency if spent else None,
        method=outcome.method,
    )
    commit = outcome.commit
    payload = ActionExecutedPayload(
        tool=outcome.manifest.id,
        args=dict(outcome.args),
        result=outcome.result,
        commit=None
        if commit is None
        else InvocationRecord.from_invocation(commit.tool, dict(commit.args)),
    )
    undo = outcome.undo
    undo_value: JsonValue = None
    if undo is not None:
        undo_value = InvocationRecord.from_invocation(undo.tool, dict(undo.args)).model_dump(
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
