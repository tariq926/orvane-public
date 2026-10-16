"""Planner-facing entry: policy, token, action, verify, then commit or roll back (U5, U19).

Every run is recorded in the Ledger, verified or not, and the undo stack is the Ledger's own
projection (`UndoHistory`, ADR 0019). A compensation, whether "undo that" or a rollback, names
the action it reverses through `caused_by`, which is how the stack learns it was reversed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, final

from pydantic import JsonValue

from orvane.action.errors import (
    ActionError,
    ActionNotVerifiedError,
    NothingToUndoError,
    NotUndoableError,
    UndoError,
)
from orvane.action.ledger import action_executed_draft, action_unverified_draft
from orvane.action.registry import ToolRegistry
from orvane.action.runner import ActionRunner
from orvane.action.types import (
    UNDO_TOOL,
    Rollback,
    RunReport,
    ToolInvocation,
    ToolOutcome,
    Unverified,
    Verified,
)
from orvane.glassbox.errors import PolicyDeniedError
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.policy import PolicyDecision, PolicyEngine
from orvane.glassbox.public_tools import PUBLIC_TOOLS
from orvane.glassbox.tokens import BoundTokenGate, TokenStore
from orvane.glassbox.undo import UndoEntry, UndoHistory
from orvane.kernel.events import EventId, LedgerRecord, SessionId
from orvane.kernel.risk import RiskTier
from orvane.kernel.writer import EventWriter

SELF_CONFIRMING_UNDO_BELOW: Final = RiskTier.DESTRUCTIVE
"""Asking to undo confirms a compensation below this tier; at it, explicit confirmation is
needed, as for any tier 3 action, and voice can never give it (AGENTS.md invariant 8)."""
UNDO_ACTION_ARG: Final = "action"
"""`__undo__` argument naming the action to undo; without it, the most recent one is undone."""


@final
@dataclass(slots=True)
class ActionGateway:
    """Runs tools only after policy approval and token minting, and records every run."""

    registry: ToolRegistry
    runner: ActionRunner
    policy: PolicyEngine
    tokens: TokenStore
    mode: ModeDefinition
    writer: EventWriter
    session: SessionId
    history: UndoHistory

    async def execute(
        self,
        invocation: ToolInvocation,
        *,
        principal: str,
    ) -> ToolOutcome:
        """Check policy, mint a token, run and verify the tool, and record it.

        `__undo__` reverses the most recent action, or with an `action` argument the action with
        that event id.

        Returns:
            The outcome of an action whose postcondition held.

        Raises:
            PolicyDeniedError: The tool is internal, or the mode does not allow it.
            ConfirmationRequiredError: The tool's tier needs confirmation first.
            ExecutionError: The tool failed without reporting success.
            ActionNotVerifiedError: The tool ran but its effect could not be confirmed; the
                error says whether it was rolled back.
            NothingToUndoError: Asked to undo, with nothing (or no such action) to undo.
            NotUndoableError: Asked to undo an action that has no undo.
            UndoError: The undo request carried arguments other than an action id.
        """
        if invocation.tool == UNDO_TOOL:
            return await self._undo(invocation, principal=principal)
        if invocation.tool not in PUBLIC_TOOLS:
            raise PolicyDeniedError("this tool cannot be invoked directly")
        manifest = self.registry.manifest(invocation.tool)
        self.policy.require_allow(manifest, self.mode, confirmed=invocation.confirmed)
        return await self._run_allowed(invocation, principal=principal, reverses=None)

    async def _undo(self, invocation: ToolInvocation, *, principal: str) -> ToolOutcome:
        """Reverse one action that has not been reversed yet.

        Asking to undo stands in for confirming the compensation unless it is tier 3 or above
        (`SELF_CONFIRMING_UNDO_BELOW`); then `confirmed` must come from an explicit approval. A
        refused undo writes nothing, so the action stays undoable and can be confirmed later.
        """
        if set(invocation.args) - {UNDO_ACTION_ARG}:
            raise UndoError("an undo takes only the id of the action to undo")
        entry = await self._entry_to_undo(invocation.args.get(UNDO_ACTION_ARG))
        if entry.undo is None:
            raise NotUndoableError(entry.tool, entry.reversibility)
        manifest = self.registry.manifest(entry.undo.tool)
        self.policy.require_allow(
            manifest,
            self.mode,
            confirmed=invocation.confirmed or manifest.risk < SELF_CONFIRMING_UNDO_BELOW,
        )
        return await self._run_allowed(entry.undo, principal=principal, reverses=entry.action)

    async def _entry_to_undo(self, action: JsonValue) -> UndoEntry:
        stack = await self.history.current()
        if action is None:
            entry = stack.latest()
        elif isinstance(action, str):
            entry = stack.find(action)
        else:
            entry = None
        if entry is None:
            raise NothingToUndoError("there is no such action to undo")
        return entry

    async def _run_allowed(
        self, invocation: ToolInvocation, *, principal: str, reverses: EventId | None
    ) -> ToolOutcome:
        """Run an invocation policy has already allowed; commit it, or roll it back and raise.

        `reverses` is the action a compensation undoes. A compensation that cannot be confirmed
        is not undone in turn: rolling back a rollback has no end, so it is reported as
        `NOT_POSSIBLE` and left to the user.
        """
        report, record = await self._run_and_record(
            invocation, principal=principal, reverses=reverses
        )
        if isinstance(report, Verified):
            return report.outcome
        compensating = reverses is not None
        rollback = (
            Rollback.NOT_POSSIBLE
            if compensating
            else await self._roll_back(report.outcome, record.event.id, principal=principal)
        )
        await self._record_unverified(
            report, rollback=rollback, compensating=compensating, about=record.event.id
        )
        raise ActionNotVerifiedError(report.outcome.manifest.id, rollback)

    async def _run_and_record(
        self, invocation: ToolInvocation, *, principal: str, reverses: EventId | None
    ) -> tuple[RunReport, LedgerRecord]:
        """Mint a token, run and verify, and record the run: it happened, confirmed or not."""
        token = self.tokens.mint(invocation, principal=principal)
        gate = BoundTokenGate(self.tokens, token.token_id)
        report = await self.runner.run(invocation, principal=principal, token_gate=gate)
        draft = action_executed_draft(
            session=self.session,
            outcome=report.outcome,
            compensating=reverses is not None,
            caused_by=reverses,
        )
        return report, await self.writer.append(draft)

    async def _roll_back(
        self, outcome: ToolOutcome, action: EventId, *, principal: str
    ) -> Rollback:
        """Undo an unconfirmed action where policy allows it without a second factor.

        The compensation goes through policy and a fresh token like any other action. When it
        needs confirmation, or fails before anything is recorded, no compensating event names
        `action`, so it stays on the undo stack for the user to reverse.
        """
        undo = outcome.undo
        if undo is None:
            return Rollback.NOT_POSSIBLE
        manifest = self.registry.manifest(undo.tool)
        decision = self.policy.evaluate(
            manifest, self.mode, confirmed=manifest.risk < SELF_CONFIRMING_UNDO_BELOW
        )
        if decision is PolicyDecision.DENY:
            return Rollback.NOT_POSSIBLE
        if decision is PolicyDecision.CONFIRM:
            return Rollback.AWAITING_UNDO
        try:
            report, record = await self._run_and_record(undo, principal=principal, reverses=action)
        except ActionError:
            return Rollback.FAILED
        if isinstance(report, Unverified):
            await self._record_unverified(
                report, rollback=Rollback.NOT_POSSIBLE, compensating=True, about=record.event.id
            )
            return Rollback.FAILED
        return Rollback.ROLLED_BACK

    async def _record_unverified(
        self, report: Unverified, *, rollback: Rollback, compensating: bool, about: EventId
    ) -> None:
        draft = action_unverified_draft(
            session=self.session,
            report=report,
            rollback=rollback,
            compensating=compensating,
            caused_by=about,
        )
        await self.writer.append(draft)
