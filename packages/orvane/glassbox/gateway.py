"""Planner-facing entry: policy, token, action, verify, journal."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final, final

from orvane.action.errors import UndoError
from orvane.action.ledger import action_executed_draft
from orvane.action.registry import ToolRegistry
from orvane.action.runner import ActionRunner
from orvane.action.types import ToolInvocation, ToolOutcome
from orvane.glassbox.errors import PolicyDeniedError
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.policy import PolicyEngine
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
        """Preflight, mint a token, run the tool, verify, and journal undo."""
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
        """Mint a token, run, journal and record an invocation policy has already allowed."""
        token = self.tokens.mint(invocation, principal=principal)
        gate = BoundTokenGate(self.tokens, token.token_id)
        outcome = await self.runner.run(invocation, principal=principal, token_gate=gate)
        if invocation.tool in PUBLIC_TOOLS and not compensating:
            self.journal.push(outcome)
        await self._record(outcome, compensating=compensating)
        return outcome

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

    def replace_journal(self, journal: ActionJournal) -> None:
        """Swap the undo stack (for example after rebuilding from the Ledger)."""
        self.journal = journal
