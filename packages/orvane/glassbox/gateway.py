"""Planner-facing entry: policy, token, action, verify, then commit, hold or roll back (U5, U19).

Every run is recorded in the Ledger, verified or not, and the undo stack is the Ledger's own
projection (`UndoHistory`, ADR 0019). A compensation, whether "undo that" or a rollback, names
the action it reverses through `caused_by`, which is how the stack learns it was reversed.

A verified delayable (R2) action is held in the Outbox (ADR 0020): a countdown task commits it
after `hold_s` unless it is undone first. One lock serializes undo, commit and cancel, and each
re-reads the stack under it, so a held action is either committed or cancelled, never both.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Final, final

from pydantic import JsonValue

from orvane.action.errors import (
    ActionError,
    ActionNotVerifiedError,
    ExecutionError,
    NothingToUndoError,
    NotUndoableError,
    UndoError,
)
from orvane.action.ladder import MAX_ATTEMPTS
from orvane.action.ledger import action_executed_draft, action_unverified_draft
from orvane.action.manifest import ToolManifest
from orvane.action.previews import preview
from orvane.action.registry import ToolRegistry
from orvane.action.runner import ActionRunner
from orvane.action.types import (
    UNDO_TOOL,
    Rollback,
    RunReport,
    RunRole,
    ToolInvocation,
    ToolOutcome,
    Unverified,
    Verified,
)
from orvane.common.errors import OrvaneError
from orvane.common.log import get_logger
from orvane.glassbox.approvals import (
    ApprovalBook,
    ApprovalCard,
    ApprovalRequest,
    Approver,
    Decision,
    Factor,
    SystemAuthenticator,
    approval_draft,
)
from orvane.glassbox.errors import (
    ApprovalExpiredError,
    ConfirmationRequiredError,
    FlowDeniedError,
    GlassBoxError,
    NothingToExplainError,
    PolicyDeniedError,
    SystemAuthenticationFailedError,
    WrongCodeError,
)
from orvane.glassbox.explain import explain
from orvane.glassbox.flow_policy import NEVER_UNTRUSTED
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.policy import PolicyDecision, PolicyEngine
from orvane.glassbox.public_tools import PUBLIC_TOOLS
from orvane.glassbox.safety import Brake
from orvane.glassbox.spending import SpendingGuard
from orvane.glassbox.tokens import BoundTokenGate, TokenStore
from orvane.glassbox.undo import UndoEntry, UndoHistory
from orvane.kernel.events import EventId, LedgerRecord, SessionId
from orvane.kernel.risk import Reversibility, RiskTier
from orvane.kernel.taint import SOURCE_WORDS, Provenance
from orvane.kernel.writer import EventWriter

SELF_CONFIRMING_UNDO_BELOW: Final = RiskTier.DESTRUCTIVE
"""Asking to undo confirms a compensation below this tier; at it, explicit confirmation is
needed, as for any tier 3 action, and voice can never give it (AGENTS.md invariant 8)."""
UNDO_ACTION_ARG: Final = "action"
"""`__undo__` argument naming the action to undo; without it, the most recent one is undone."""
DEFAULT_HOLD_S: Final = 10.0
"""How long a delayable action waits in the Outbox before it commits (blueprint U19)."""
OUTBOX_PRINCIPAL: Final = "system:outbox"
"""Who commits and cancels held actions when no user is asking."""

Sleep = Callable[[float], Awaitable[None]]

_log = get_logger(__name__)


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
    brake: Brake
    approvals: ApprovalBook
    home: Path
    """Paths in previews are shown relative to it."""
    spending: SpendingGuard
    hold_s: float = DEFAULT_HOLD_S
    sleep: Sleep = asyncio.sleep
    public_tools: frozenset[str] = PUBLIC_TOOLS
    """The tools a principal may name; every other tool is internal."""
    system_auth: SystemAuthenticator | None = None
    """Shows the system password dialog for `Factor.SYSTEM` approvals; None without polkit."""
    _settle: asyncio.Lock = field(init=False, default_factory=asyncio.Lock)
    _timers: dict[EventId, asyncio.Task[None]] = field(init=False, default_factory=dict)

    async def execute(
        self,
        invocation: ToolInvocation,
        *,
        principal: str,
        since: int | None = None,
        cause: EventId | None = None,
    ) -> ToolOutcome:
        """Check policy, mint a token, run and verify the tool, and record it.

        `__undo__` reverses the most recent action, or with an `action` argument the action with
        that event id. A verified delayable action is returned as held: it commits after
        `hold_s` unless undone first.

        Args:
            invocation: The tool and arguments, or `__undo__`.
            principal: Who asks.
            since: The `Brake` epoch when the request began; a stop since then refuses it.
            cause: The `request.received` event that asked for it, for Explain-Why.

        Returns:
            The outcome of an action whose postcondition held.

        Raises:
            PolicyDeniedError: The tool is internal, or the mode does not allow it.
            InvalidArgumentsError: The arguments could never run; nothing was asked or done.
            ConfirmationRequiredError: The tool's tier needs confirmation first.
            ExecutionError: The tool failed without reporting success.
            ActionNotVerifiedError: The tool ran but its effect could not be confirmed; the
                error says whether it was rolled back.
            NothingToUndoError: Asked to undo, with nothing (or no such action) to undo.
            NotUndoableError: Asked to undo an action that has no undo, or has committed.
            UndoError: The undo request carried arguments other than an action id.
            StoppedError: A stop came after the request began.
            SafeModeError: Safe mode is on and this is not an undo.
        """
        await self.brake.admit(since=since, undo=invocation.tool == UNDO_TOOL)
        if invocation.tool == UNDO_TOOL:
            return await self._undo(invocation, principal=principal, cause=cause)
        if invocation.tool not in self.public_tools:
            raise PolicyDeniedError("this tool cannot be invoked directly")
        await self._allow_or_ask(
            invocation, invocation, principal=principal, confirmed=invocation.confirmed, cause=cause
        )
        return await self._run_allowed(invocation, principal=principal, cause=cause)

    async def approve(
        self, approval: str, *, approver: Approver, principal: str, code: str | None = None
    ) -> ToolOutcome:
        """Grant `approval` and run exactly the previewed action, re-checking brake and policy.

        A `Factor.SYSTEM` approval is checked first (typed, open, in time) and only then shows
        the system password dialog, so neither a spoken yes nor a stale approval opens one.

        Raises:
            TypedApprovalRequiredError: The grant was spoken.
            NoSuchApprovalError: It is not open for this approver.
            ApprovalExpiredError: It was not granted in time.
            SecondFactorRequiredError: It needs the code or the system password, not given.
            WrongCodeError: The code is wrong.
            SystemAuthenticationFailedError: The system password was not confirmed.
            StoppedError, SafeModeError, PolicyDeniedError: As for `execute`, checked again now.
        """
        opened = self.approvals.peek(approval)
        authenticated = False
        if opened is not None and opened[0].factor is Factor.SYSTEM:
            authenticated = await self._system_password(approval, approver=approver)
        try:
            granted = self.approvals.take(
                approval, approver=approver, code=code, system_authenticated=authenticated
            )
        except ApprovalExpiredError:
            if opened is not None:
                await self._record_decision(*opened, Decision.EXPIRED)
            raise
        except WrongCodeError as err:
            if opened is not None and err.attempts_left == 0:
                await self._record_decision(*opened, Decision.WRONG_CODE)
            raise
        await self._record_decision(granted.card, granted.cause, Decision.APPROVED, approver)
        return await self.execute(granted.invocation, principal=principal, cause=granted.cause)

    async def explain(self, action: EventId | None) -> str:
        """Explain why `action` happened, or the most recent action when None (Explain-Why).

        Raises:
            NothingToExplainError: No action has this id, or none has been done.
        """
        if action is None:
            latest = (await self.history.current()).latest()
            if latest is None:
                raise NothingToExplainError("nothing has been done yet")
            action = latest.action
        return await asyncio.to_thread(
            explain,
            self.history.ledger,
            action,
            registry=self.registry,
            home=self.home,
            hold_s=self.hold_s,
        )

    async def _system_password(self, approval: str, *, approver: Approver) -> bool:
        """Ask for the system password for `approval`; False when there is no polkit.

        Raises:
            TypedApprovalRequiredError, NoSuchApprovalError, ApprovalExpiredError: As `ready`.
            SystemAuthenticationFailedError: The password was not confirmed.
        """
        card = self.approvals.ready(approval, approver=approver)
        if self.system_auth is None:
            return False
        if await self.system_auth.authenticate(card, timeout_s=float(card.expires_in_s)):
            return True
        opened = self.approvals.peek(approval)
        left = self.approvals.not_authenticated(approval)
        if left == 0 and opened is not None:
            await self._record_decision(*opened, Decision.NOT_AUTHENTICATED)
        raise SystemAuthenticationFailedError(left)

    async def decline(self, approval: str) -> ApprovalCard:
        """Close `approval` without running it.

        Raises:
            NoSuchApprovalError: It is not open.
        """
        card = self.approvals.decline(approval)
        await self._record_decision(card, None, Decision.DECLINED)
        return card

    async def void_approvals(self) -> int:
        """Close every open approval, as a stop does; return how many there were."""
        voided = self.approvals.void_all()
        for card in voided:
            await self._record_decision(card, None, Decision.VOIDED)
        return len(voided)

    async def _allow_or_ask(
        self,
        runs: ToolInvocation,
        granted: ToolInvocation,
        *,
        principal: str,
        confirmed: bool,
        cause: EventId | None,
    ) -> None:
        """Let an allowed action through, refuse a denied one, and preview one that needs a yes.

        `runs` is what will run and be previewed (for an undo, its compensation); `granted` is
        what granting the approval re-submits.

        Admission comes first: arguments that could never run are refused before spending,
        policy or a card, so the user is never asked to approve the impossible.

        Raises:
            InvalidArgumentsError: The arguments could never run.
            SpendingError: It spends money the budget cannot account for.
            SpendingCapError: It would go over a spending cap.
            PolicyDeniedError: The mode does not allow it.
            ConfirmationRequiredError: It needs confirmation; the error carries the card.
        """
        await self.registry.admit(runs)
        manifest = self.registry.manifest(runs.tool)
        _refuse_untrusted_floor(manifest, runs)
        spend = await self.spending.check(manifest, runs.args)
        decision = self.policy.evaluate(manifest, self.mode, confirmed=confirmed)
        if decision is PolicyDecision.DENY:
            raise PolicyDeniedError("the policy engine denied this action")
        irreversible = manifest.reversibility is Reversibility.IRREVERSIBLE
        untrusted = tuple(item for item in runs.provenance if item.confirm)
        if decision is PolicyDecision.ALLOW and (
            confirmed or not (spend or irreversible or untrusted)
        ):
            return
        # Anything that costs money, cannot be undone, or carries a value from outside the
        # trust boundary needs an approval, whatever its tier and mode (Spending Guardrails;
        # blueprint 13.4 for R3; U7 for untrusted values).
        shown = preview(manifest, runs.args, home=self.home, hold_s=self.hold_s)
        if spend:
            shown = replace(
                shown, consequence=f"{shown.consequence} {self.spending.describe(spend)}"
            )
        if untrusted:
            shown = replace(shown, consequence=f"{shown.consequence} {_origins(untrusted)}")
        card = self.approvals.open(
            ApprovalRequest(
                granted,
                manifest,
                principal,
                shown,
                cause=cause,
                require_code=bool(spend) and self.spending.needs_code(spend),
            )
        )
        await self.writer.append(approval_draft(card, session=self.session, cause=cause))
        raise ConfirmationRequiredError("this action needs confirmation", card=card)

    async def _record_decision(
        self,
        card: ApprovalCard,
        cause: EventId | None,
        outcome: Decision,
        approver: Approver | None = None,
    ) -> None:
        draft = approval_draft(
            card, session=self.session, outcome=outcome, cause=cause, approver=approver
        )
        await self.writer.append(draft)

    async def commit_held(self, action: EventId) -> None:
        """Finish the held action `action` now, unless it was undone or already finished.

        The original confirmation carries over to the commit, but safe mode and the mode are
        checked again: in safe mode, or if the mode no longer allows the commit, the action is
        cancelled instead. Failures are logged, not raised: no one is waiting on a countdown, and
        a held action that could not commit stays held until it is cancelled.
        """
        async with self._settle:
            entry = (await self.history.current()).find(action)
            if entry is None or entry.commit is None:
                return
            if await self.brake.safe_mode():
                _log.info("outbox.commit_refused_in_safe_mode", tool=entry.tool)
                await self._cancel_locked(entry)
                return
            manifest = self.registry.manifest(entry.commit.tool)
            if (
                self.policy.evaluate(manifest, self.mode, confirmed=True)
                is not PolicyDecision.ALLOW
            ):
                _log.info("outbox.commit_refused_by_mode", tool=entry.tool)
                await self._cancel_locked(entry)
                return
            await self._commit_locked(entry, entry.commit)

    async def cancel_held(self) -> int:
        """Cancel every action waiting in the Outbox and return how many were put back.

        Run at start-up, where a countdown that was not seen through must not end in an
        irreversible commit, and by the panic phrase. An action whose cancel fails stays held and
        is logged.
        """
        cancelled = 0
        async with self._settle:
            for entry in (await self.history.current()).entries():
                if entry.held and await self._cancel_locked(entry):
                    cancelled += 1
        return cancelled

    async def join_outbox(self) -> None:
        """Wait until every countdown has ended, by committing, being cancelled or stopping."""
        # Only running countdowns are awaited: a finished one may stay listed until its done
        # callback runs, and awaiting finished tasks would never yield to let it run.
        while running := [timer for timer in self._timers.values() if not timer.done()]:
            await asyncio.gather(*running, return_exceptions=True)

    async def aclose(self) -> None:
        """Stop every countdown without committing; the next start cancels what is held."""
        for timer in self._timers.values():
            timer.cancel()
        await self.join_outbox()

    async def _undo(
        self, invocation: ToolInvocation, *, principal: str, cause: EventId | None
    ) -> ToolOutcome:
        """Reverse one action that has not been reversed yet.

        Asking to undo stands in for confirming the compensation unless it is tier 3 or above
        (`SELF_CONFIRMING_UNDO_BELOW`); then `confirmed` must come from an explicit approval. A
        refused undo writes nothing, so the action stays undoable and can be confirmed later.
        """
        if set(invocation.args) - {UNDO_ACTION_ARG}:
            raise UndoError("an undo takes only the id of the action to undo")
        async with self._settle:
            entry = await self._entry_to_undo(invocation.args.get(UNDO_ACTION_ARG))
            if entry.undo is None:
                raise NotUndoableError(entry.tool, entry.reversibility)
            manifest = self.registry.manifest(entry.undo.tool)
            await self._allow_or_ask(
                entry.undo,
                ToolInvocation(UNDO_TOOL, {UNDO_ACTION_ARG: entry.action}),
                principal=principal,
                confirmed=invocation.confirmed or manifest.risk < SELF_CONFIRMING_UNDO_BELOW,
                cause=cause,
            )
            outcome = await self._run_allowed(entry.undo, principal=principal, reverses=entry)
            self._stop_countdown(entry.action)
            return outcome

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
        self,
        invocation: ToolInvocation,
        *,
        principal: str,
        reverses: UndoEntry | None = None,
        cause: EventId | None = None,
    ) -> ToolOutcome:
        """Run an invocation policy has already allowed; commit or hold it, or roll it back.

        `reverses` is the action an undo reverses; `cause` is the request an action answers.
        Either becomes the run's `caused_by`. An undo that cannot be confirmed is not undone in
        turn: rolling back a rollback has no end, so it is reported as `NOT_POSSIBLE` and left to
        the user.

        A tool with a second method (U4) is retried on it once: at once when the first could
        not act, and after a confirmed rollback when its effect could not be confirmed. Every
        run is recorded, so the Ledger shows each attempt and its rollback.
        """
        role = RunRole.ACTION if reverses is None else RunRole.UNDO
        caused_by = cause if reverses is None else reverses.action
        ways = min(len(self.registry.methods(invocation.tool)), MAX_ATTEMPTS)
        method = 0
        while True:
            report, record, method = await self._attempt(
                invocation,
                principal=principal,
                role=role,
                caused_by=caused_by,
                method=method,
                ways=ways,
            )
            if isinstance(report, Verified):
                if role is RunRole.ACTION and _is_delayable(report.outcome):
                    self._start_countdown(record.event.id)
                return report.outcome
            rollback = (
                Rollback.NOT_POSSIBLE
                if role is RunRole.UNDO
                else await self._roll_back(report.outcome, record.event.id, principal=principal)
            )
            await self._record_unverified(
                report, rollback=rollback, compensating=role is RunRole.UNDO, about=record.event.id
            )
            retry = role is RunRole.ACTION and rollback is Rollback.ROLLED_BACK
            if not retry or method + 1 >= ways:
                raise ActionNotVerifiedError(report.outcome.manifest.id, rollback)
            method += 1
            _log.info("action.retry_other_method", tool=invocation.tool, after="unverified")

    async def _attempt(  # noqa: PLR0913 - one run's identity: what, who, why, and which way
        self,
        invocation: ToolInvocation,
        *,
        principal: str,
        role: RunRole,
        caused_by: EventId | None,
        method: int,
        ways: int,
    ) -> tuple[RunReport, LedgerRecord, int]:
        """Run on `method`; if it could not act at all, once more on the next of `ways` methods.

        A method that raised did nothing (handlers fail before their effect), so the next one is
        tried without a rollback. Returns the report, its record and the method that ran.

        Raises:
            ExecutionError: The last method tried could not act either.
        """
        try:
            report, record = await self._run_and_record(
                invocation, principal=principal, role=role, caused_by=caused_by, method=method
            )
        except ExecutionError:
            if method + 1 >= ways:
                raise
            _log.info("action.retry_other_method", tool=invocation.tool, after="failed")
            method += 1
            report, record = await self._run_and_record(
                invocation, principal=principal, role=role, caused_by=caused_by, method=method
            )
        return report, record, method

    async def _run_and_record(
        self,
        invocation: ToolInvocation,
        *,
        principal: str,
        role: RunRole,
        caused_by: EventId | None,
        method: int = 0,
    ) -> tuple[RunReport, LedgerRecord]:
        """Mint a token, run and verify, and record the run: it happened, confirmed or not."""
        token = self.tokens.mint(invocation, principal=principal)
        gate = BoundTokenGate(self.tokens, token.token_id)
        report = await self.runner.run(
            invocation, principal=principal, token_gate=gate, method=method
        )
        draft = action_executed_draft(
            session=self.session, outcome=report.outcome, role=role, caused_by=caused_by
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
            report, record = await self._run_and_record(
                undo, principal=principal, role=RunRole.UNDO, caused_by=action
            )
        except ActionError:
            return Rollback.FAILED
        if isinstance(report, Unverified):
            await self._record_unverified(
                report, rollback=Rollback.NOT_POSSIBLE, compensating=True, about=record.event.id
            )
            return Rollback.FAILED
        return Rollback.ROLLED_BACK

    async def _commit_locked(self, entry: UndoEntry, commit: ToolInvocation) -> None:
        """Run `entry`'s `commit`; the caller holds the lock and has checked policy."""
        try:
            report, record = await self._run_and_record(
                commit, principal=OUTBOX_PRINCIPAL, role=RunRole.COMMIT, caused_by=entry.action
            )
        except ActionError as err:
            _log.warning("outbox.commit_failed", tool=entry.tool, reason=type(err).__name__)
            return
        if isinstance(report, Unverified):
            await self._record_unverified(
                report, rollback=Rollback.NOT_POSSIBLE, compensating=False, about=record.event.id
            )
            _log.warning("outbox.commit_unverified", tool=entry.tool)

    async def _cancel_locked(self, entry: UndoEntry) -> bool:
        """Put a held action back; the caller holds the lock. Return whether it was put back."""
        self._stop_countdown(entry.action)
        undo = entry.undo
        if undo is None:
            return False
        manifest = self.registry.manifest(undo.tool)
        try:
            self.policy.require_allow(
                manifest, self.mode, confirmed=manifest.risk < SELF_CONFIRMING_UNDO_BELOW
            )
            await self._run_allowed(undo, principal=OUTBOX_PRINCIPAL, reverses=entry)
        except (ActionError, GlassBoxError) as err:
            _log.warning("outbox.cancel_failed", tool=entry.tool, reason=type(err).__name__)
            return False
        return True

    def _start_countdown(self, action: EventId) -> None:
        timer = asyncio.get_running_loop().create_task(self._commit_when_due(action))
        self._timers[action] = timer
        timer.add_done_callback(lambda done: self._forget_countdown(action, done))

    async def _commit_when_due(self, action: EventId) -> None:
        await self.sleep(self.hold_s)
        try:
            await self.commit_held(action)
        except OrvaneError as err:
            # A countdown task has no caller to raise to; the action stays held and is logged.
            _log.warning("outbox.countdown_failed", reason=type(err).__name__)

    def _stop_countdown(self, action: EventId) -> None:
        timer = self._timers.get(action)
        if timer is not None and timer is not asyncio.current_task():
            timer.cancel()

    def _forget_countdown(self, action: EventId, done: asyncio.Task[None]) -> None:
        if self._timers.get(action) is done:
            del self._timers[action]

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


def _refuse_untrusted_floor(manifest: ToolManifest, invocation: ToolInvocation) -> None:
    """Refuse untrusted values in paths, commands or payments, or in undeclared arguments.

    The interpreter refuses these first; this is the gateway's own floor, so no caller that
    skips the interpreter can get one through (ADR 0029).

    Raises:
        FlowDeniedError: An untrusted value is in such an argument.
    """
    for item in invocation.provenance:
        sink = manifest.arguments.get(item.argument)
        if sink is None or sink in NEVER_UNTRUSTED:
            raise FlowDeniedError(manifest.id, item.argument, sink, item.sources)


def _origins(untrusted: tuple[Provenance, ...]) -> str:
    """Say, in Orvane's own words, which arguments came from where."""
    return " ".join(
        f"The {item.argument.replace('_', ' ')} comes from "
        f"{' and '.join(sorted({SOURCE_WORDS[source] for source in item.sources}))}, "
        "not from you."
        for item in untrusted
    )


def _is_delayable(outcome: ToolOutcome) -> bool:
    return outcome.manifest.reversibility is Reversibility.DELAYABLE
