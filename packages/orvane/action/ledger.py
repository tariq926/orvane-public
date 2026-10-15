"""Append `action.executed` events through the kernel Ledger."""

from __future__ import annotations

from typing import Final

from pydantic import JsonValue

from orvane.action.event_types import (
    ACTION_EXECUTED_EVENT_TYPE,
    ActionExecutedMeta,
    ActionExecutedPayload,
    ActionUndoRecord,
)
from orvane.action.types import ToolInvocation, ToolOutcome
from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import EventDraft, SessionId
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

ACTION_EVENT_SPECS: Final = (ACTION_EXECUTED_SPEC,)


def action_executed_draft(
    *,
    session: SessionId,
    outcome: ToolOutcome,
    undo: ToolInvocation | None,
    data_class: DataClass = DataClass.PERSONAL,
    compensating: bool = False,
) -> EventDraft:
    """Build a draft for one successful tool execution."""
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
    )
