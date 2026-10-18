"""One utterance, typed or spoken, through reflex, planner, policy, gateway and Ledger.

The HTTP route and the voice session both call `handle_utterance`, so a spoken transcript takes
exactly the path typed text does and can never reach the OS any other way. Nothing here sets
`confirmed`: an utterance alone never satisfies a confirmation, which is what keeps voice from
authorizing tier 2 and 3 actions (AGENTS.md invariant 8).
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Final

from pydantic import JsonValue

from orvane.action.errors import ActionNotVerifiedError, NothingToUndoError, NotUndoableError
from orvane.action.types import Rollback, ToolInvocation, ToolOutcome
from orvane.common.errors import OrvaneError
from orvane.common.secrets_shield import shield
from orvane.glassbox.approvals import ApprovalCard, Approver
from orvane.glassbox.errors import (
    ConfirmationRequiredError,
    NoSuchApprovalError,
    NothingToExplainError,
)
from orvane.glassbox.explain import Channel, Route, request_draft
from orvane.glassbox.safety import StopSource
from orvane.kernel.events import EventId
from orvane.kernel.risk import Reversibility
from orvane.reflex.catalog import CONTROL_KINDS, Intent, IntentKind
from orvane.reflex.intent_tools import invocation_for
from orvane.reflex.matcher import ReflexMatch, Unmatched
from orvane.voice.latency import Stage, StageMarker
from orvane.voice.macros import VoiceMacro, match_macro
from orvane.voice.sentences import split_sentences
from orvane_daemon.composition import DaemonServices
from orvane_daemon.planner import (
    PlannerDeps,
    PlannerResult,
    cloud_request,
    stream_plan_utterance,
)

TIME_REPLY_FORMAT: Final = "It is %H:%M on %A, %B %d, %Y."
VOICE_PRINCIPAL: Final = "user:voice"
_FIRST: Final = CONTROL_KINDS | {IntentKind.CONFIRM, IntentKind.DECLINE}
_ANSWERED_HERE: Final = frozenset({IntentKind.TELL_TIME, IntentKind.WHY})
"""Intents answered in words without acting or asking a model."""
NOTHING_TO_EXPLAIN: Final = "I haven't done anything to explain yet."
"""Intents handled before macros and the planner: the kill switch, and yes or no."""
"""Who a spoken utterance comes from; its control phrases are recorded as spoken."""


@dataclass(frozen=True, slots=True)
class Replied:
    """The assistant answered in words.

    `account` is Orvane's own words for the turn, for the conversation; it is not part of the
    outcome's value, and it never repeats a `text` that holds untrusted content.
    """

    text: str
    account: str | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class Acted:
    """A tool ran, passed policy and verification, and was recorded."""

    tool: str
    result: JsonValue
    account: str | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class Held:
    """A delayable action is waiting in the Outbox; it happens in `seconds` unless undone."""

    tool: str
    seconds: int


@dataclass(frozen=True, slots=True)
class Stopped:
    """A stop or panic: everything asked for so far is refused and the Outbox is empty."""

    cancelled: int
    safe_mode: bool


@dataclass(frozen=True, slots=True)
class NeedsApproval:
    """The action is previewed and waits for a grant: a yes, or the code shown on screen.

    `window` says whether Orvane's approval window opened for it (ADR 0034).
    """

    card: ApprovalCard
    window: bool = field(default=False, compare=False)


@dataclass(frozen=True, slots=True)
class Declined:
    """The action waiting for a yes was refused, and will not run."""


@dataclass(frozen=True, slots=True)
class NoMatch:
    """Nothing understood the utterance; `reason` is a fixed code, never the text."""

    reason: str


@dataclass(frozen=True, slots=True)
class Denied:
    """Policy or a component refused; `reason` names the error type, never its message."""

    reason: str
    needs_confirmation: bool = False


@dataclass(frozen=True, slots=True)
class Unconfirmed:
    """A tool ran but its effect could not be confirmed, so it is not reported as done."""

    tool: str
    rollback: Rollback


@dataclass(frozen=True, slots=True)
class CannotUndo:
    """Nothing was undone: nothing is left (`tool` is None), or the latest action has no undo."""

    tool: str | None
    reversibility: Reversibility | None


UtteranceOutcome = (
    Replied
    | Acted
    | Held
    | Stopped
    | NeedsApproval
    | Declined
    | NoMatch
    | Denied
    | Unconfirmed
    | CannotUndo
)


async def handle_utterance(
    services: DaemonServices,
    text: str,
    *,
    principal: str,
    marker: StageMarker | None = None,
) -> UtteranceOutcome:
    """Recognise and carry out one utterance.

    Args:
        services: The daemon's services.
        text: What the user typed or said.
        principal: Who is asking, for capability tokens and attribution.
        marker: Receives `ROUTED` once the reflex layer has decided, and `FIRST_MODEL_TEXT`
            when the planner's model first answers; voice turns pass their timer.

    Returns:
        What happened. Refusals and failures are outcomes, not exceptions.
    """
    outcome: UtteranceOutcome | None = None
    async for item in stream_utterance(services, text, principal=principal, marker=marker):
        if isinstance(item, str):
            continue
        outcome = item
    return outcome if outcome is not None else NoMatch(reason="empty")


async def stream_utterance(  # noqa: PLR0913 - the request's parts, passed down to macro steps
    services: DaemonServices,
    text: str,
    *,
    principal: str,
    marker: StageMarker | None = None,
    since: int | None = None,
    cause: EventId | None = None,
) -> AsyncIterator[str | UtteranceOutcome]:
    """Carry out one utterance, yielding reply sentences as they become speakable.

    A request (not a routine's step, which comes with its routine's `cause`) is remembered in
    the conversation with Orvane's own account of it, before its outcome is yielded, so the next
    request can follow on from it. See `_carry_out` for the rest.
    """
    said = cloud_request(text)[0]
    async for item in _carry_out(
        services, text, principal=principal, marker=marker, since=since, cause=cause
    ):
        shown = item
        if cause is None and not isinstance(item, str):
            shown = _offer_window(services, item, principal=principal)
            services.conversation.remember(services.session, said=said, did=account_of(shown))
        yield shown


async def _carry_out(  # noqa: PLR0913 - the request's parts, passed down to macro steps
    services: DaemonServices,
    text: str,
    *,
    principal: str,
    marker: StageMarker | None,
    since: int | None,
    cause: EventId | None,
) -> AsyncIterator[str | UtteranceOutcome]:
    """Carry out one utterance, yielding reply sentences as they become speakable.

    Reflex and tool outcomes yield a single final `UtteranceOutcome` (no prior sentences).
    Model text replies yield each sentence as soon as it is complete, then a final `Replied`.
    Action completions yield `Acted` after the tool runs (any speculative sentences already
    yielded from text deltas stay as spoken).

    Control phrases (stop, cancel, panic) and yes or no are handled first and never reach a
    macro or a model. Every action is asked for with the stop epoch from when the utterance
    began (`since`), so a stop said meanwhile refuses it. A request that may act is recorded
    once its route is known (`cause`, for Explain-Why); a macro's steps share their macro's
    epoch and request.
    """
    services.gateway.session = services.session
    since = services.gateway.brake.epoch if since is None else since
    match = services.reflex.match(text)
    if isinstance(match, ReflexMatch) and match.intent.kind in _FIRST:
        _mark(marker, Stage.ROUTED)
        yield await _first(services, match.intent, principal)
        return
    macro = match_macro(text, services.macros)
    _mark(marker, Stage.ROUTED)
    turn = _Turn(principal, marker, since)
    if macro is not None:
        request = await _requested(services, text, Route.MACRO, turn, cause)
        async for item in _stream_macro(services, macro, request):
            yield item
        return
    if isinstance(match, ReflexMatch) and match.intent.kind in _ANSWERED_HERE:
        replied = await _answer_here(services, match.intent)
        for sentence in split_sentences(replied.text):
            yield sentence
        yield replied
        return
    invocation = None if isinstance(match, Unmatched) else invocation_for(match.intent)
    route = Route.PLANNER if invocation is None else Route.REFLEX
    request = await _requested(services, text, route, turn, cause)
    if invocation is not None:
        yield await _act(services, invocation, request)
        return
    reason = match.reason.value if isinstance(match, Unmatched) else "no_tool"
    async for item in _stream_plan(services, text, request, reason=reason):
        yield item


async def _requested(
    services: DaemonServices, text: str, route: Route, turn: _Turn, cause: EventId | None
) -> _Request:
    """Record the request unless a macro already did, and gather what acting on it needs."""
    if cause is None:
        channel = Channel.VOICE if turn.principal == VOICE_PRINCIPAL else Channel.TYPED
        draft = request_draft(text, channel=channel, route=route, session=services.session)
        cause = (await services.gateway.writer.append(draft)).event.id
    return _Request(turn.principal, turn.marker, turn.since, cause)


async def _stream_macro(
    services: DaemonServices, macro: VoiceMacro, request: _Request
) -> AsyncIterator[str | UtteranceOutcome]:
    for step in macro.steps:
        steps = stream_utterance(
            services,
            step,
            principal=request.principal,
            marker=request.marker,
            since=request.since,
            cause=request.cause,
        )
        async for item in steps:
            yield item
    finished = Replied(text=f"Finished {macro.id}.", account=f"Orvane ran the routine {macro.id}.")
    for sentence in split_sentences(finished.text):
        yield sentence
    yield finished


async def _answer_here(services: DaemonServices, intent: Intent) -> Replied:
    """Answer what needs no action and no model: the time, or why the last action happened."""
    if intent.kind is IntentKind.WHY:
        try:
            # The explanation can quote an action's arguments, so it is not remembered.
            return Replied(
                await services.gateway.explain(None),
                account="Orvane explained why the last action happened.",
            )
        except NothingToExplainError:
            return Replied(NOTHING_TO_EXPLAIN, account="Orvane had nothing to explain.")
    told = datetime.now(tz=UTC).astimezone().strftime(TIME_REPLY_FORMAT)
    return Replied(told, account=f"Orvane told the user the time: {told}")


def outcome_body(outcome: UtteranceOutcome) -> dict[str, JsonValue]:
    """Return the `/v1/utterance` response body for `outcome`."""
    match outcome:
        case Replied(text=text):
            return {"kind": "reply", "text": shield(text)}
        case Acted(tool=tool, result=result):
            return {"kind": "action", "tool": tool, "result": result}
        case Held(tool=tool, seconds=seconds):
            return {"kind": "held", "tool": tool, "seconds": seconds}
        case Stopped() | NeedsApproval() | Declined():
            return _control_body(outcome)
        case NoMatch(reason=reason):
            return {"kind": "no_match", "reason": reason}
        case Denied() | Unconfirmed() | CannotUndo():
            return _not_done_body(outcome)


def _control_body(outcome: Stopped | NeedsApproval | Declined) -> dict[str, JsonValue]:
    """The body for a stop, a preview waiting for approval, or a declined one."""
    match outcome:
        case Stopped(cancelled=cancelled, safe_mode=safe_mode):
            return {"kind": "stopped", "cancelled": cancelled, "safe_mode": safe_mode}
        case NeedsApproval(card=card, window=window):
            return {"kind": "approval", **card_body(card), "window": window}
        case Declined():
            return {"kind": "declined"}


def _not_done_body(outcome: Denied | Unconfirmed | CannotUndo) -> dict[str, JsonValue]:
    """The body for a refusal, an unconfirmed action, or an undo that did not run."""
    match outcome:
        case Denied(reason=reason):
            return {"kind": "denied", "reason": reason}
        case Unconfirmed(tool=tool, rollback=rollback):
            return {"kind": "unconfirmed", "tool": tool, "rollback": rollback.value}
        case CannotUndo(tool=tool, reversibility=reversibility):
            return {
                "kind": "cannot_undo",
                "tool": tool,
                "reversibility": None if reversibility is None else reversibility.value,
            }


async def _first(services: DaemonServices, intent: Intent, principal: str) -> UtteranceOutcome:
    """Handle what never waits for a macro or a model: stop, panic, and yes or no."""
    if intent.kind in CONTROL_KINDS:
        return await _control(services, intent, principal)
    return await _answer(services, intent, principal)


async def _answer(services: DaemonServices, intent: Intent, principal: str) -> UtteranceOutcome:
    """Grant or decline the newest approval this principal asked for: "yes" or "no".

    A spoken yes grants only what voice asked for, and never an approval that needs a code.
    """
    card = services.gateway.approvals.latest(principal=principal)
    if card is None:
        return Denied(reason=NoSuchApprovalError.__name__)
    try:
        if intent.kind is IntentKind.DECLINE:
            await services.gateway.decline(card.approval)
            return Declined()
        approver = Approver.VOICE if principal == VOICE_PRINCIPAL else Approver.TYPED
        outcome = await services.gateway.approve(
            card.approval, approver=approver, principal=principal
        )
    except OrvaneError as err:
        return refusal(err)
    return acted(outcome, hold_s=services.gateway.hold_s)


async def _control(services: DaemonServices, intent: Intent, principal: str) -> UtteranceOutcome:
    """Stop or panic, from a control phrase; never involves a model."""
    source = StopSource.VOICE if principal == VOICE_PRINCIPAL else StopSource.TYPED
    if intent.kind is IntentKind.PANIC:
        report = await services.kill_switch.panic(source)
    else:
        report = await services.kill_switch.stop(source)
    return Stopped(cancelled=report.cancelled, safe_mode=report.safe_mode)


async def _act(
    services: DaemonServices, invocation: ToolInvocation, request: _Request
) -> UtteranceOutcome:
    try:
        outcome = await services.gateway.execute(
            invocation, principal=request.principal, since=request.since, cause=request.cause
        )
    except OrvaneError as err:
        return refusal(err)
    return acted(outcome, hold_s=services.gateway.hold_s)


def acted(outcome: ToolOutcome, *, hold_s: float) -> Acted | Held:
    """Report a verified action: done, or for a delayable one, held for `hold_s` seconds."""
    if outcome.manifest.reversibility is Reversibility.DELAYABLE:
        return Held(tool=outcome.manifest.id, seconds=math.ceil(hold_s))
    return Acted(tool=outcome.manifest.id, result=outcome.result)


@dataclass(frozen=True, slots=True)
class _Turn:
    """Who asked, the turn's timer, and the stop epoch when the utterance began."""

    principal: str
    marker: StageMarker | None
    since: int


@dataclass(frozen=True, slots=True)
class _Request:
    """Who asked, the turn's timer, the stop epoch when it began, and its recorded request."""

    principal: str
    marker: StageMarker | None
    since: int
    cause: EventId


async def _stream_plan(
    services: DaemonServices, text: str, request: _Request, *, reason: str
) -> AsyncIterator[str | UtteranceOutcome]:
    text, cloud_requested = cloud_request(text)
    client = services.model_client
    if client is None:
        yield NoMatch(reason)
        return
    deps = PlannerDeps(
        client=client,
        gateway=services.gateway,
        registry=services.registry,
        session=services.session,
        principal=request.principal,
        marker=request.marker,
        since=request.since,
        cause=request.cause,
        flow_policy=services.flow_policy,
        reader=services.web_reader,
        searcher=services.web_searcher,
        cloud=services.cloud_router,
        cloud_client=services.cloud_client,
        cloud_requested=cloud_requested,
        cloud_voice=request.principal == VOICE_PRINCIPAL,
        history=services.conversation.recall(services.session),
        opened=await asyncio.to_thread(_opened_names, services),
    )
    try:
        async for item in stream_plan_utterance(deps, text):
            if isinstance(item, str):
                yield item
                continue
            yield _outcome_from_plan(item, reason=reason, hold_s=services.gateway.hold_s)
    except OrvaneError as err:
        yield refusal(err)


def _offer_window(
    services: DaemonServices, outcome: UtteranceOutcome, *, principal: str
) -> UtteranceOutcome:
    """`outcome`, with Orvane's approval window opened for it if it waits for approval."""
    if not isinstance(outcome, NeedsApproval) or services.approval_windows is None:
        return outcome
    opened = services.approval_windows.offer(outcome.card, principal=principal)
    return replace(outcome, window=opened)


def _opened_names(services: DaemonServices) -> tuple[str, ...]:
    """The installed names of the apps Orvane opened that still run, each once. Blocking."""
    catalog = services.app_catalog
    names = (
        catalog.name_of(app.app_id) if catalog is not None else app.app_id
        for app in services.opened_apps.running()
    )
    return tuple(dict.fromkeys(names))


def _outcome_from_plan(planned: PlannerResult, *, reason: str, hold_s: float) -> UtteranceOutcome:
    if planned.kind == "action" and planned.outcome is not None:
        done = acted(planned.outcome, hold_s=hold_s)
        if isinstance(done, Acted) and planned.account is not None:
            return replace(done, account=planned.account)
        return done
    if planned.kind == "reply" and planned.text:
        return Replied(planned.text, account=planned.account)
    return NoMatch(reason)


def account_of(outcome: UtteranceOutcome) -> str:  # noqa: PLR0911 - one sentence per outcome
    """Orvane's own words for what a turn did, for the conversation.

    A reply or action carries its account when Orvane wrote one. Otherwise the account is a fixed
    sentence naming only the tool and how it ended: never an argument or a preview, which can
    hold content from an untrusted source.
    """
    match outcome:
        case Replied(account=str() as told) | Acted(account=str() as told):
            return told
        case Replied():
            return "Orvane replied."
        case Acted(tool=tool):
            return f"Orvane ran {tool}: done."
        case Held(tool=tool, seconds=seconds):
            return f"Orvane ran {tool}; it happens in {seconds} seconds unless the user undoes it."
        case Stopped(safe_mode=safe_mode):
            return "Orvane stopped everything" + (" and entered safe mode." if safe_mode else ".")
        case NeedsApproval(card=card):
            return f"Orvane asked the user to approve {card.tool}; it has not run."
        case Declined():
            return "The user declined the waiting action, so it did not run."
        case NoMatch():
            return "Orvane could not help with that."
        case Denied(reason=reason):
            return f"Orvane did not do it ({reason})."
        case Unconfirmed(tool=tool):
            return f"Orvane ran {tool}, but could not confirm that it worked."
        case CannotUndo(tool=None):
            return "There was nothing to undo."
        case CannotUndo(tool=tool):
            return f"Orvane could not undo {tool}."


def card_body(card: ApprovalCard) -> dict[str, JsonValue]:
    """The JSON form of a preview card; it never holds a code, which the card does not have."""
    return {
        "approval": card.approval,
        "tool": card.tool,
        "risk": int(card.risk),
        "reversibility": card.reversibility.value,
        "summary": card.summary,
        "consequence": card.consequence,
        "factor": card.factor.value,
        "expires_in_s": card.expires_in_s,
    }


def refusal(err: OrvaneError) -> Denied | Unconfirmed | CannotUndo | NeedsApproval:
    """Return how to report `err`: a preview to approve, unconfirmed, not undone, or refused."""
    if isinstance(err, ConfirmationRequiredError) and err.card is not None:
        return NeedsApproval(err.card)
    if isinstance(err, ActionNotVerifiedError):
        return Unconfirmed(tool=err.tool, rollback=err.rollback)
    if isinstance(err, NotUndoableError):
        return CannotUndo(tool=err.tool, reversibility=err.reversibility)
    if isinstance(err, NothingToUndoError):
        return CannotUndo(tool=None, reversibility=None)
    return Denied(
        reason=type(err).__name__,
        needs_confirmation=isinstance(err, ConfirmationRequiredError),
    )


def _mark(marker: StageMarker | None, stage: Stage) -> None:
    if marker is not None:
        marker.mark(stage)
