"""Planner when reflex does not match: reasoner with tools and clock context."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final, Literal

from orvane.action.registry import ToolRegistry
from orvane.action.tool_specs import public_tool_specs
from orvane.action.types import ToolInvocation, ToolOutcome
from orvane.cognition.client import CallContext, Completion, ModelClient, TextDelta
from orvane.cognition.messages import ChatMessage, ChatRequest, Role, ToolCall
from orvane.cognition.tiers import Tier
from orvane.glassbox.flow_policy import FlowPolicy, shipped_flow_policy
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.handles import HandleStore
from orvane.glassbox.interpreter import interpret
from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import EventId, SessionId
from orvane.voice.latency import Stage, StageMarker
from orvane.voice.sentences import SentenceBuffer

PRINCIPAL_DAEMON: Final = "user:daemon-client"


def system_context_message() -> str:
    """Orvane system context: local clock only, no network."""
    now = datetime.now(tz=UTC).astimezone()
    return (
        "You are Orvane, a local assistant on the user's computer. "
        f"Current local date and time: {now.strftime('%A, %Y-%m-%d %H:%M:%S %Z')}. "
        "Use the provided tools for file, volume, app, and note actions. "
        "Reply briefly when no tool is needed."
    )


@dataclass(frozen=True, slots=True)
class PlannerResult:
    """Outcome of one planner pass."""

    kind: Literal["reply", "action", "empty"]
    text: str | None = None
    outcome: ToolOutcome | None = None


@dataclass(frozen=True, slots=True)
class PlannerDeps:
    """Dependencies for one planner invocation."""

    client: ModelClient
    gateway: ActionGateway
    registry: ToolRegistry
    session: SessionId
    principal: str = PRINCIPAL_DAEMON
    marker: StageMarker | None = None
    """Receives `FIRST_MODEL_TEXT` when the model's first output arrives (voice latency)."""
    since: int | None = None
    """The stop epoch when the request began; a stop while the model thinks refuses its call."""
    cause: EventId | None = None
    """The recorded request, so the action the model chose can be explained."""
    flow_policy: FlowPolicy = field(default_factory=shipped_flow_policy)
    """Where untrusted values may go; the model's tool call is interpreted against it (U7)."""
    handles: HandleStore = field(default_factory=HandleStore)
    """This request's handles; the model is shown their labels, never their values."""


async def plan_utterance(deps: PlannerDeps, text: str) -> PlannerResult:
    """Run the reasoner tier; execute at most one tool call through the gateway."""
    result: PlannerResult | None = None
    async for item in stream_plan_utterance(deps, text):
        if isinstance(item, PlannerResult):
            result = item
    return result if result is not None else PlannerResult(kind="empty")


async def stream_plan_utterance(deps: PlannerDeps, text: str) -> AsyncIterator[str | PlannerResult]:
    """Stream reply sentences as the model writes them; yield a final `PlannerResult`.

    Sentences are yielded as soon as their end punctuation arrives. If the completion is a
    tool call, any partial sentences already yielded stay spoken and the result is `action`
    after the gateway runs. An empty or missing completion yields `empty`.
    """
    request = ChatRequest(
        messages=(
            ChatMessage(role=Role.SYSTEM, content=system_context_message()),
            ChatMessage(role=Role.USER, content=text),
        ),
        tools=public_tool_specs(deps.registry),
        max_tokens=512,
    )
    context = CallContext(session=deps.session, data_class=DataClass.PERSONAL)
    completion: Completion | None = None
    marker = deps.marker
    buffer = SentenceBuffer()
    async for event in deps.client.chat(Tier.REASONER, request, context):
        if marker is not None:
            marker.mark(Stage.FIRST_MODEL_TEXT)
            marker = None
        if isinstance(event, TextDelta):
            for sentence in buffer.push(event.text):
                yield sentence
        elif isinstance(event, Completion):
            completion = event
    if completion is None:
        yield PlannerResult(kind="empty")
        return
    response = completion.response
    if response.tool_calls:
        call = response.tool_calls[0]
        outcome = await deps.gateway.execute(
            _invocation_from_call(call, deps),
            principal=deps.principal,
            since=deps.since,
            cause=deps.cause,
        )
        yield PlannerResult(kind="action", outcome=outcome)
        return
    for sentence in buffer.flush():
        yield sentence
    content = response.content.strip()
    if content:
        yield PlannerResult(kind="reply", text=content)
    else:
        yield PlannerResult(kind="empty")


async def router_reply(client: ModelClient, *, session: SessionId, text: str) -> str:
    """Ask the router tier for a short answer (fallback when reasoner is disabled)."""
    request = ChatRequest(
        messages=(
            ChatMessage(role=Role.SYSTEM, content=system_context_message()),
            ChatMessage(role=Role.USER, content=text),
        ),
        max_tokens=256,
    )
    context = CallContext(session=session, data_class=DataClass.PERSONAL)
    parts: list[str] = []
    async for event in client.chat(Tier.ROUTER, request, context):
        if isinstance(event, TextDelta):
            parts.append(event.text)
    return "".join(parts).strip()


def _invocation_from_call(call: ToolCall, deps: PlannerDeps) -> ToolInvocation:
    """Interpret the model's call: resolve its handles where the flow policy lets them go.

    Raises:
        UnknownHandleError, HandleInterpolationError, FlowDeniedError: As `interpret`.
    """
    args = dict(call.arguments) if isinstance(call.arguments, dict) else {}
    return interpret(
        call.name, args, store=deps.handles, registry=deps.registry, policy=deps.flow_policy
    )
