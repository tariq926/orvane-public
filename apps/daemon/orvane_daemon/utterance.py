"""One utterance, typed or spoken, through reflex, planner, policy, gateway and Ledger.

The HTTP route and the voice session both call `handle_utterance`, so a spoken transcript takes
exactly the path typed text does and can never reach the OS any other way. Nothing here sets
`confirmed`: an utterance alone never satisfies a confirmation, which is what keeps voice from
authorizing tier 2 and 3 actions (AGENTS.md invariant 8).
"""

from __future__ import annotations

import math
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from pydantic import JsonValue

from orvane.action.errors import ActionNotVerifiedError, NothingToUndoError, NotUndoableError
from orvane.action.types import Rollback, ToolInvocation, ToolOutcome
from orvane.common.errors import OrvaneError
from orvane.glassbox.errors import ConfirmationRequiredError
from orvane.kernel.risk import Reversibility
from orvane.reflex.intent_tools import invocation_for
from orvane.reflex.matcher import Unmatched
from orvane.voice.latency import Stage, StageMarker
from orvane.voice.macros import match_macro
from orvane.voice.sentences import split_sentences
from orvane_daemon.composition import DaemonServices
from orvane_daemon.planner import PlannerDeps, PlannerResult, stream_plan_utterance

TIME_REPLY_FORMAT: Final = "It is %H:%M on %A, %B %d, %Y."


@dataclass(frozen=True, slots=True)
class Replied:
    """The assistant answered in words."""

    text: str


@dataclass(frozen=True, slots=True)
class Acted:
    """A tool ran, passed policy and verification, and was recorded."""

    tool: str
    result: JsonValue


@dataclass(frozen=True, slots=True)
class Held:
    """A delayable action is waiting in the Outbox; it happens in `seconds` unless undone."""

    tool: str
    seconds: int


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


UtteranceOutcome = Replied | Acted | Held | NoMatch | Denied | Unconfirmed | CannotUndo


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


async def stream_utterance(
    services: DaemonServices,
    text: str,
    *,
    principal: str,
    marker: StageMarker | None = None,
) -> AsyncIterator[str | UtteranceOutcome]:
    """Carry out one utterance, yielding reply sentences as they become speakable.

    Reflex and tool outcomes yield a single final `UtteranceOutcome` (no prior sentences).
    Model text replies yield each sentence as soon as it is complete, then a final `Replied`.
    Action completions yield `Acted` after the tool runs (any speculative sentences already
    yielded from text deltas stay as spoken).
    """
    services.gateway.session = services.session
    macro = match_macro(text, services.macros)
    if macro is not None:
        _mark(marker, Stage.ROUTED)
        for step in macro.steps:
            async for item in stream_utterance(services, step, principal=principal, marker=marker):
                yield item
        finished = Replied(text=f"Finished {macro.id}.")
        for sentence in split_sentences(finished.text):
            yield sentence
        yield finished
        return
    match = services.reflex.match(text)
    _mark(marker, Stage.ROUTED)
    if isinstance(match, Unmatched):
        async for item in _stream_plan(
            services, text, principal, marker, reason=match.reason.value
        ):
            yield item
        return
    if match.intent.kind == "time.tell":
        replied = Replied(datetime.now(tz=UTC).astimezone().strftime(TIME_REPLY_FORMAT))
        for sentence in split_sentences(replied.text):
            yield sentence
        yield replied
        return
    invocation = invocation_for(match.intent)
    if invocation is None:
        async for item in _stream_plan(services, text, principal, marker, reason="no_tool"):
            yield item
        return
    yield await _act(services, invocation, principal)


def outcome_body(outcome: UtteranceOutcome) -> dict[str, JsonValue]:
    """Return the `/v1/utterance` response body for `outcome`."""
    match outcome:
        case Replied(text=text):
            return {"kind": "reply", "text": text}
        case Acted(tool=tool, result=result):
            return {"kind": "action", "tool": tool, "result": result}
        case Held(tool=tool, seconds=seconds):
            return {"kind": "held", "tool": tool, "seconds": seconds}
        case NoMatch(reason=reason):
            return {"kind": "no_match", "reason": reason}
        case Denied() | Unconfirmed() | CannotUndo():
            return _not_done_body(outcome)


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


async def _act(
    services: DaemonServices, invocation: ToolInvocation, principal: str
) -> UtteranceOutcome:
    try:
        outcome = await services.gateway.execute(invocation, principal=principal)
    except OrvaneError as err:
        return refusal(err)
    return acted(outcome, hold_s=services.gateway.hold_s)


def acted(outcome: ToolOutcome, *, hold_s: float) -> Acted | Held:
    """Report a verified action: done, or for a delayable one, held for `hold_s` seconds."""
    if outcome.manifest.reversibility is Reversibility.DELAYABLE:
        return Held(tool=outcome.manifest.id, seconds=math.ceil(hold_s))
    return Acted(tool=outcome.manifest.id, result=outcome.result)


async def _stream_plan(
    services: DaemonServices,
    text: str,
    principal: str,
    marker: StageMarker | None,
    *,
    reason: str,
) -> AsyncIterator[str | UtteranceOutcome]:
    client = services.model_client
    if client is None:
        yield NoMatch(reason)
        return
    deps = PlannerDeps(
        client=client,
        gateway=services.gateway,
        registry=services.registry,
        session=services.session,
        principal=principal,
        marker=marker,
    )
    try:
        async for item in stream_plan_utterance(deps, text):
            if isinstance(item, str):
                yield item
                continue
            yield _outcome_from_plan(item, reason=reason, hold_s=services.gateway.hold_s)
    except OrvaneError as err:
        yield refusal(err)


def _outcome_from_plan(planned: PlannerResult, *, reason: str, hold_s: float) -> UtteranceOutcome:
    if planned.kind == "action" and planned.outcome is not None:
        return acted(planned.outcome, hold_s=hold_s)
    if planned.kind == "reply" and planned.text:
        return Replied(planned.text)
    return NoMatch(reason)


def refusal(err: OrvaneError) -> Denied | Unconfirmed | CannotUndo:
    """Return how to report `err`: unconfirmed, not undone, or refused naming only its type."""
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
