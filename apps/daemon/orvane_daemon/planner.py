"""Planner when reflex does not match: reasoner with tools and clock context."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal

from orvane.action.registry import ToolRegistry
from orvane.action.tool_specs import public_tool_specs
from orvane.action.types import ToolInvocation, ToolOutcome
from orvane.cognition.client import CallContext, Completion, ModelClient, TextDelta
from orvane.cognition.messages import ChatMessage, ChatRequest, Role, ToolCall
from orvane.cognition.tiers import Tier
from orvane.glassbox.gateway import ActionGateway
from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import SessionId
from orvane.voice.latency import Stage, StageMarker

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


async def plan_utterance(deps: PlannerDeps, text: str) -> PlannerResult:
    """Run the reasoner tier; execute at most one tool call through the gateway."""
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
    async for event in deps.client.chat(Tier.REASONER, request, context):
        if marker is not None:
            marker.mark(Stage.FIRST_MODEL_TEXT)
            marker = None
        if isinstance(event, Completion):
            completion = event
    if completion is None:
        return PlannerResult(kind="empty")
    response = completion.response
    if response.tool_calls:
        call = response.tool_calls[0]
        outcome = await deps.gateway.execute(_invocation_from_call(call), principal=deps.principal)
        return PlannerResult(kind="action", outcome=outcome)
    content = response.content.strip()
    if content:
        return PlannerResult(kind="reply", text=content)
    return PlannerResult(kind="empty")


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


def _invocation_from_call(call: ToolCall) -> ToolInvocation:
    args = dict(call.arguments) if isinstance(call.arguments, dict) else {}
    return ToolInvocation(call.name, args)
