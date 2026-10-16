"""Planner-facing entry: policy, token, action, verify, then commit or roll back (U5)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final, final

from orvane.action.errors import ActionError, ActionNotVerifiedError, UndoError
from orvane.action.ledger import action_executed_draft, action_unverified_draft
from orvane.action.registry import ToolRegistry
from orvane.action.runner import ActionRunner
from orvane.action.types import (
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
from orvane.glassbox.tokens import BoundTokenGate, TokenStore
from orvane.kernel.events import SessionId
from orvane.kernel.risk import Reversibility, RiskTier
from orvane.kernel.writer import EventWriter

MAX_UNDO_DEPTH: Final = 64
SELF_CONFIRMING_UNDO_BELOW: Final = RiskTier.DESTRUCTIVE
"""Asking to undo confirms a compensation below this tier; at it, explicit confirmation is
needed, as for any tier 3 action, and voice can never give it (AGENTS.md invariant 8)."""
PUBLIC_TOOLS: Final = frozenset(
    {
        "files.create_folder",
        "files.move",
        "system.set_volume",
        "apps.open",
        "notes.create",
        "system.type_text",
    }
)


@final
@dataclass
class ActionJournal:
    """Per-session stack of outcomes that can be undone (R0 with an undo invocation)."""

    _stack: list[ToolOutcome] = field(default_factory=list)

    def push(self, outcome: ToolOutcome) -> None:
        """Remember `outcome` if it can be undone later."""
        if outcome.undo is not None and outcome.manifest.reversibility is Reversibility.REVERSIBLE:
            self._stack.append(outcome)
            if len(self._stack) > MAX_UNDO_DEPTH:
                self._stack.pop(0)

    def peek_undo(self) -> ToolInvocation | None:
        """Return the invocation `pop_undo` would return, leaving the stack unchanged."""
        for outcome in reversed(self._stack):
            if outcome.undo is not None:
                return outcome.undo
        return None

    def pop_undo(self) -> ToolInvocation | None:
        """Return the next compensating invocation, skipping entries without undo."""
        while self._stack:
            outcome = self._stack.pop()
            if outcome.undo is not None:
                return outcome.undo
        return None


@final
@dataclass(slots=True)
class ActionGateway:
    """Runs tools only after policy approval and token minting."""

    registry: ToolRegistry
    runner: ActionRunner
    policy: PolicyEngine
    tokens: TokenStore
    mode: ModeDefinition
    journal: ActionJournal
    session: SessionId | None = None
    action_writer: EventWriter | None = None

    async def execute(
        self,
        invocation: ToolInvocation,
        *,
        principal: str,
    ) -> ToolOutcome:
        """Check policy, mint a token, run and verify the tool, then journal its undo.

        Returns:
            The outcome of an action whose postcondition held.

        Raises:
            PolicyDeniedError: The tool is internal, or the mode does not allow it.
            ConfirmationRequiredError: The tool's tier needs confirmation first.
            ExecutionError: The tool failed without reporting success.
            ActionNotVerifiedError: The tool ran but its effect could not be confirmed; the
                error says whether it was rolled back.
            UndoError: Asked to undo with nothing to undo.
        """
        if invocation.tool == "__undo__":
            outcome = await self.undo_last(principal=principal, confirmed=invocation.confirmed)
            if outcome is None:
                raise UndoError("nothing to undo")
            return outcome
        if invocation.tool not in PUBLIC_TOOLS:
            raise PolicyDeniedError("this tool cannot be invoked directly")
        return await self._run_authorized(invocation, principal=principal)

    async def undo_last(self, *, principal: str, confirmed: bool = False) -> ToolOutcome | None:
        """Run the compensating invocation for the last R0 action, if any.

        Asking to undo stands in for confirming the compensation unless it is tier 3 or above
        (`SELF_CONFIRMING_UNDO_BELOW`); then `confirmed` must come from an explicit approval.
        A refused undo stays on the stack, so it can be confirmed and retried.

        Raises:
            ConfirmationRequiredError: The compensation needs explicit confirmation.
            PolicyDeniedError: The current mode does not allow the compensation.
        """
        undo = self.journal.peek_undo()
        if undo is None:
            return None
        manifest = self.registry.manifest(undo.tool)
        self.policy.require_allow(
            manifest,
            self.mode,
            confirmed=confirmed or manifest.risk < SELF_CONFIRMING_UNDO_BELOW,
        )
        self.journal.pop_undo()
        return await self._run_allowed(undo, principal=principal, compensating=True)

    async def _run_authorized(self, invocation: ToolInvocation, *, principal: str) -> ToolOutcome:
        manifest = self.registry.manifest(invocation.tool)
        self.policy.require_allow(manifest, self.mode, confirmed=invocation.confirmed)
        return await self._run_allowed(invocation, principal=principal, compensating=False)

    async def _run_allowed(
        self, invocation: ToolInvocation, *, principal: str, compensating: bool
    ) -> ToolOutcome:
        """Run an invocation policy has already allowed; commit it, or roll it back and raise.

        An undo that cannot be confirmed is not undone in turn: rolling back a rollback has no
        end, so it is reported as `NOT_POSSIBLE` and left to the user.
        """
        report = await self._run_and_record(
            invocation, principal=principal, compensating=compensating
        )
        if isinstance(report, Verified):
            if not compensating:
                self._journal_public(report.outcome)
            return report.outcome
        rollback = (
            Rollback.NOT_POSSIBLE
            if compensating
            else await self._roll_back(report.outcome, principal=principal)
        )
        await self._record_unverified(report, rollback=rollback, compensating=compensating)
        raise ActionNotVerifiedError(report.outcome.manifest.id, rollback)

    async def _run_and_record(
        self, invocation: ToolInvocation, *, principal: str, compensating: bool
    ) -> RunReport:
        """Mint a token, run and verify, and record the run: it happened, confirmed or not."""
        token = self.tokens.mint(invocation, principal=principal)
        gate = BoundTokenGate(self.tokens, token.token_id)
        report = await self.runner.run(invocation, principal=principal, token_gate=gate)
        await self._record(report.outcome, compensating=compensating)
        return report

    async def _roll_back(self, outcome: ToolOutcome, *, principal: str) -> Rollback:
        """Undo an unconfirmed action where policy allows it without a second factor.

        The compensation goes through policy and a fresh token like any other action. When it
        needs confirmation, or could not run at all, the action stays on the undo stack so "undo
        that" can still reverse it; the Ledger agrees, since no compensating event was written.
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
            self._journal_public(outcome)
            return Rollback.AWAITING_UNDO
        try:
            report = await self._run_and_record(undo, principal=principal, compensating=True)
        except ActionError:
            self._journal_public(outcome)
            return Rollback.FAILED
        if isinstance(report, Unverified):
            await self._record_unverified(report, rollback=Rollback.NOT_POSSIBLE, compensating=True)
            return Rollback.FAILED
        return Rollback.ROLLED_BACK

    def _journal_public(self, outcome: ToolOutcome) -> None:
        if outcome.manifest.id in PUBLIC_TOOLS:
            self.journal.push(outcome)

    async def _record(self, outcome: ToolOutcome, *, compensating: bool = False) -> None:
        if self.action_writer is None or self.session is None:
            return
        draft = action_executed_draft(
            session=self.session,
            outcome=outcome,
            undo=outcome.undo,
            compensating=compensating,
        )
        await self.action_writer.append(draft)

    async def _record_unverified(
        self, report: Unverified, *, rollback: Rollback, compensating: bool
    ) -> None:
        if self.action_writer is None or self.session is None:
            return
        draft = action_unverified_draft(
            session=self.session, report=report, rollback=rollback, compensating=compensating
        )
        await self.action_writer.append(draft)

    def replace_journal(self, journal: ActionJournal) -> None:
        """Swap the undo stack (for example after rebuilding from the Ledger)."""
        self.journal = journal
