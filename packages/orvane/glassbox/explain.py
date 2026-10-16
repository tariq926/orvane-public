"""Explain-Why: what was asked, how Orvane decided, and what it did (catalog 57, ADR 0023).

Every request whose route is known is recorded as `request.received`, and the actions it causes
point back to it through `caused_by`. An explanation is rebuilt from those records with fixed
sentences, never by a model, so it cannot invent a reason. It names the request (or says it was
forgotten), the route, what the action did and how reversible it is, and whether the user
approved it. The text recorded and the text explained both pass the Secrets Shield.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from orvane.action.event_types import (
    ACTION_EXECUTED_EVENT_TYPE,
    ActionExecutedMeta,
    ActionExecutedPayload,
)
from orvane.action.previews import preview
from orvane.action.registry import ToolRegistry
from orvane.common.secrets_shield import shield
from orvane.glassbox.approvals import APPROVAL_DECIDED_EVENT_TYPE, Decision
from orvane.glassbox.errors import NothingToExplainError
from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import UnknownEventError
from orvane.kernel.events import EventDraft, EventId, OpenedEvent, Revealed, SessionId
from orvane.kernel.ledger import Ledger
from orvane.kernel.registry import EventSpec

REQUEST_RECEIVED_EVENT_TYPE: Final = "request.received"
MAX_REQUEST_CHARS: Final = 2000


class Channel(StrEnum):
    """How a request arrived."""

    VOICE = "voice"
    TYPED = "typed"


class Route(StrEnum):
    """How Orvane decided what to do about a request."""

    REFLEX = "reflex"
    """Recognised by the reflex layer, without a model."""
    PLANNER = "planner"
    """Chosen by the planner model."""
    MACRO = "macro"
    """A step of a voice macro."""
    DIRECT = "direct"
    """A tool asked for by name through the API."""


def _channel(value: object) -> Channel:
    if isinstance(value, Channel):
        return value
    if not isinstance(value, str):
        raise TypeError("a channel must be voice or typed")
    return Channel(value)


def _route(value: object) -> Route:
    if isinstance(value, Route):
        return value
    if not isinstance(value, str):
        raise TypeError("a route must be one of the request routes")
    return Route(value)


class RequestMeta(BaseModel):
    """Plaintext metadata of `request.received`: how it arrived and was routed, never what."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    channel: Annotated[Channel, BeforeValidator(_channel)]
    route: Annotated[Route, BeforeValidator(_route)]


class RequestPayload(RequestMeta):
    """Encrypted payload of `request.received`: what was asked, with secrets already hidden."""

    text: Annotated[str, Field(max_length=MAX_REQUEST_CHARS)]


REQUEST_EVENT_SPECS: Final = (
    EventSpec(
        event_type=REQUEST_RECEIVED_EVENT_TYPE,
        payload=RequestPayload,
        meta=RequestMeta,
        data_classes=frozenset({DataClass.PERSONAL}),
        actors=r"^(user|system)$",
    ),
)


def request_draft(text: str, *, channel: Channel, route: Route, session: SessionId) -> EventDraft:
    """Record a request; its text passes the Secrets Shield first and is cut to a bounded length."""
    payload = RequestPayload(channel=channel, route=route, text=shield(text)[:MAX_REQUEST_CHARS])
    return EventDraft(
        session=session,
        type=REQUEST_RECEIVED_EVENT_TYPE,
        data_class=DataClass.PERSONAL,
        payload=payload.model_dump(mode="json"),
        meta=RequestMeta(channel=channel, route=route).model_dump(mode="json"),
    )


_HOW: Final = {
    Route.REFLEX: "Orvane recognised it directly, without a model.",
    Route.PLANNER: "The planner model chose this action.",
    Route.MACRO: "It was a step of one of your voice macros.",
    Route.DIRECT: "It was asked for by name.",
}
_BY: Final = {Channel.VOICE: "by voice", Channel.TYPED: "by typing"}


def explain(
    ledger: Ledger, action: EventId, *, registry: ToolRegistry, home: Path, hold_s: float
) -> str:
    """Explain the `action.executed` event `action`. Blocking: it reads the Ledger.

    Raises:
        NothingToExplainError: No action has this id, or its record can no longer be read.
    """
    opened = _get(ledger, action)
    sealed = opened.record.event
    if sealed.type != ACTION_EXECUTED_EVENT_TYPE:
        raise NothingToExplainError("there is no such action to explain")
    meta = ActionExecutedMeta.model_validate(dict(sealed.meta))
    if not isinstance(opened.content, Revealed):
        # The metadata survives a forget; what it was asked to do does not.
        return f"It ran {meta.tool}, but the rest of its record has been forgotten."
    payload = ActionExecutedPayload.model_validate(opened.content.payload)
    args = payload.args if isinstance(payload.args, dict) else {}
    shown = preview(registry.manifest(meta.tool), args, home=home, hold_s=hold_s)
    did = f"It did this: {shown.summary}. {shown.consequence}"
    if meta.compensating:
        return shield(f"It undid an earlier action. {did}")
    if meta.commits:
        return shield(f"It finished an action held in the Outbox. {did}")
    asked = _asked(ledger, sealed.caused_by)
    approved = _approval(ledger, sealed.caused_by, before=opened.record.seq)
    return shield(" ".join(part for part in (asked, did, approved) if part))


def _asked(ledger: Ledger, cause: EventId | None) -> str:
    if cause is None:
        return "No request was recorded for it."
    request = _get(ledger, cause)
    if not isinstance(request.content, Revealed):
        return "The request behind this has been forgotten."
    payload = RequestPayload.model_validate(request.content.payload)
    when = _clock(request.record.event.ts_us)
    return f'You asked "{payload.text}" {_BY[payload.channel]} at {when}. {_HOW[payload.route]}'


def _approval(ledger: Ledger, cause: EventId | None, *, before: int) -> str | None:
    """Say when the user approved the action, if an approval for its request was granted."""
    if cause is None:
        return None
    start = _get(ledger, cause).record.seq
    for opened in ledger.iter_events(after_seq=start):
        sealed = opened.record.event
        if opened.record.seq >= before:
            break
        if (
            sealed.type == APPROVAL_DECIDED_EVENT_TYPE
            and sealed.caused_by == cause
            and sealed.meta.get("outcome") == Decision.APPROVED.value
        ):
            return f"You approved it by typing at {_clock(sealed.ts_us)}."
    return None


def _get(ledger: Ledger, event: EventId) -> OpenedEvent:
    try:
        return ledger.get(event)
    except UnknownEventError:
        raise NothingToExplainError("there is no such action to explain") from None


def _clock(ts_us: int) -> str:
    return f"{datetime.fromtimestamp(ts_us / 1_000_000).astimezone():%H:%M}"
