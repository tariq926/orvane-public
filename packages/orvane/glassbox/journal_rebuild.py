"""Rebuild the in-memory undo journal from the Ledger (single source of truth)."""

from __future__ import annotations

from orvane.action.event_types import (
    ACTION_EXECUTED_EVENT_TYPE,
    ActionExecutedMeta,
    ActionExecutedPayload,
    ActionUndoRecord,
)
from orvane.action.registry import ToolRegistry
from orvane.action.types import Args, ToolInvocation, ToolOutcome
from orvane.glassbox.gateway import PUBLIC_TOOLS, ActionJournal
from orvane.kernel.events import Revealed, SessionId
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import Reversibility


def rebuild_undo_journal(
    ledger: Ledger,
    session: SessionId,
    registry: ToolRegistry,
) -> ActionJournal:
    """Return a journal whose undo stack matches `session` in the Ledger."""
    journal = ActionJournal()
    pending: list[ToolOutcome] = []
    for opened in ledger.iter_events(session=session):
        sealed = opened.record.event
        if sealed.type != ACTION_EXECUTED_EVENT_TYPE:
            continue
        if not isinstance(opened.content, Revealed):
            continue
        meta = ActionExecutedMeta.model_validate(dict(sealed.meta))
        payload = ActionExecutedPayload.model_validate(opened.content.payload)
        if meta.compensating:
            if pending:
                pending.pop()
            continue
        manifest = registry.manifest(payload.tool)
        undo_invocation: ToolInvocation | None = None
        if opened.content.undo is not None:
            undo_record = ActionUndoRecord.model_validate(opened.content.undo)
            undo_args: Args = dict(undo_record.args) if isinstance(undo_record.args, dict) else {}
            undo_invocation = ToolInvocation(undo_record.tool, undo_args)
        action_args: Args = dict(payload.args) if isinstance(payload.args, dict) else {}
        outcome = ToolOutcome(
            manifest=manifest,
            args=action_args,
            result=payload.result,
            undo=undo_invocation,
        )
        if (
            payload.tool in PUBLIC_TOOLS
            and meta.reversibility is Reversibility.REVERSIBLE
            and undo_invocation is not None
        ):
            pending.append(outcome)
    for outcome in pending:
        journal.push(outcome)
    return journal
