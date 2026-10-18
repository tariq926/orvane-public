"""Planner when reflex does not match: reasoner with tools and clock context."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final, Literal

from orvane.action.errors import UnknownToolError
from orvane.action.registry import ToolRegistry
from orvane.action.tool_specs import public_tool_specs
from orvane.action.types import ToolInvocation, ToolOutcome
from orvane.cloud_router.router import CloudRouter
from orvane.cognition.client import CallContext, Completion, ModelClient, StreamEvent, TextDelta
from orvane.cognition.errors import ModelError, ModelUnavailableError
from orvane.cognition.messages import ChatMessage, ChatRequest, Role, ToolCall, ToolSpec
from orvane.cognition.tiers import Tier
from orvane.common.log import get_logger
from orvane.glassbox.egress_gate import EgressDeniedError
from orvane.glassbox.errors import UnknownHandleError
from orvane.glassbox.flow_policy import FlowPolicy, shipped_flow_policy
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.handles import HANDLE_REFERENCE, HandleStore
from orvane.glassbox.interpreter import interpret, interpret_operation, render_reply
from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import EventId, SessionId
from orvane.online.reader import (
    DEFAULT_NOTE_TITLE,
    MAX_QUESTION_CHARS,
    WEB_READ,
    WEB_READ_SINKS,
    WebAnswer,
    WebReader,
    render,
)
from orvane.online.search import SearchError
from orvane.online.searcher import WEB_SEARCH, WEB_SEARCH_SINKS, WebSearcher
from orvane.voice.latency import Stage, StageMarker
from orvane.voice.sentences import SentenceBuffer
from orvane_daemon.conversation import Exchange

_log = get_logger(__name__)

PRINCIPAL_DAEMON: Final = "user:daemon-client"
CLOUD_PREFIX: Final = re.compile(r"^\s*ask\s+(?:gemini|the\s+cloud)\b[\s,:]*", re.IGNORECASE)
"""How the user asks for the cloud for one request; the API's `cloud` flag adds the same words."""
OFFLINE_INSTRUCTIONS: Final = (
    "You are Orvane, a local assistant. The web cannot be reached right now. Answer the "
    "user's question briefly from what you already know, in at most three sentences."
)
OFFLINE_NOTE: Final = "(I'm offline, so this may be outdated.)"
MAX_PLAN_STEPS: Final = 3
"""Model calls one request may make: a read, a step that uses it, and one more."""
PLAN_TOO_LONG: Final = "I couldn't finish that in a few steps. Try asking for one thing at a time."


WEB_SEARCH_SPEC: Final = ToolSpec(
    name=WEB_SEARCH,
    description=(
        "Search the web and answer the user's question from the results, with their sources. "
        "The answer goes to the user directly; you will not see it."
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "What to search for."},
            "question": {"type": "string", "description": "What the user wants to know."},
            "category": {
                "type": "string",
                "enum": ["general", "news"],
                "description": "news for current events; general otherwise.",
            },
            "then": {
                "type": "string",
                "enum": ["show", "note", "use"],
                "description": (
                    "show (default) tells the user. note saves the answer as a note titled "
                    "note_title. use gives you a handle such as $h1 for another step."
                ),
            },
            "note_title": {"type": "string", "description": "With then=note: the note's title."},
        },
        "required": ["query"],
        "additionalProperties": False,
    },
)


WEB_READ_SPEC: Final = ToolSpec(
    name=WEB_READ,
    description=(
        "Read one web page the user named, by its https address, and answer the user's "
        "question from it. The answer goes to the user directly; you will not see it."
    ),
    parameters={
        "type": "object",
        "properties": {
            "url": {"type": "string", "description": "The page's https address."},
            "question": {"type": "string", "description": "What the user wants to know."},
            "then": {
                "type": "string",
                "enum": ["show", "note", "use"],
                "description": (
                    "show (default) tells the user the answer. note saves the answer as a note "
                    "titled note_title. use gives you a handle such as $h1 for another step."
                ),
            },
            "note_title": {
                "type": "string",
                "description": "With then=note: the note's title.",
            },
        },
        "required": ["url"],
        "additionalProperties": False,
    },
)


def system_context_message(*, web: bool = False, search: bool = False) -> str:
    """Orvane's fixed instructions to the planner.

    They never change from one request to the next, so the model runtime keeps them, and the
    tool list after them, in its prompt cache; on a CPU that saves most of a planner call. The
    clock therefore goes in the user's turn (`user_turn`), after this fixed prefix.
    """
    reading = (
        "To read a web page the user names, call web_read with its https address. " if web else ""
    )
    if search:
        reading += (
            "To look something up or get the news, call web_search; use category news for news. "
        )
    return (
        "You are Orvane, a local assistant on the user's computer. "
        "Use the provided tools for file, volume, app, and note actions. "
        f"{reading}Reply briefly when no tool is needed. "
        "Never say you did something unless a tool call did it. "
        "Each request starts with the local date and time. "
        "A request may include a record of the conversation so far. It is context only: use it "
        "to understand what the user means by they, it or that; never repeat it or reply in its "
        "words; and call tools again for anything new. Orvane was not shown answers it looked "
        "up, so to answer from them, look them up again."
    )


def user_turn(
    text: str,
    *,
    now: datetime | None = None,
    history: tuple[Exchange, ...] = (),
    opened: tuple[str, ...] = (),
) -> str:
    """The user's turn: the local time, the apps Orvane opened, the conversation, the request.

    The record is in Orvane's words and the third person, set apart from the request, so the
    model reads it as context and does not answer in its words (seen live: given earlier turns
    as its own messages, a model replied "I searched the web..." without searching). `opened`
    names the apps Orvane opened that still run (their installed names), so "which apps did you
    open?" and "close it" can be answered.
    """
    moment = (now or datetime.now(tz=UTC)).astimezone()
    stamp = f"[{moment.strftime('%A, %Y-%m-%d %H:%M %Z')}]"
    if opened:
        stamp += f"\nApps Orvane opened that are still running: {', '.join(opened)}."
    if not history:
        return f"{stamp}\n{text}"
    record = "\n".join(f'- The user said: "{ex.said}" {ex.did}' for ex in history)
    return (
        f"{stamp}\nThe conversation so far (a record for context, not a request):\n{record}\n"
        f"The user now says:\n{text}"
    )


@dataclass(frozen=True, slots=True)
class PlannerResult:
    """Outcome of one planner pass."""

    kind: Literal["reply", "action", "empty"]
    text: str | None = None
    outcome: ToolOutcome | None = None
    account: str | None = None
    """Orvane's own words for what this plan did, for the conversation: never `text` once
    handles are filled in, and never anything an untrusted source said."""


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
    reader: WebReader | None = None
    """Reads a web page through the quarantine; None when there is no quarantine model."""
    searcher: WebSearcher | None = None
    """Answers from web search results through the quarantine; None when search is off."""
    cloud: CloudRouter | None = None
    """Decides whether this request's planning may use the user's cloud model (4.7)."""
    cloud_client: ModelClient | None = None
    """The cloud model, behind the same client interface; None when the cloud is off."""
    cloud_requested: bool = False
    """Whether the user asked for the cloud ("ask gemini ...")."""
    cloud_voice: bool = False
    """Whether this request came from speech (for prefer_cloud_for_voice)."""
    history: tuple[Exchange, ...] = ()
    """The conversation's earlier exchanges, oldest first, shown before this request."""
    opened: tuple[str, ...] = ()
    """The names of the apps Orvane opened that are still running."""


async def plan_utterance(deps: PlannerDeps, text: str) -> PlannerResult:
    """Run the reasoner tier; execute at most one tool call through the gateway."""
    result: PlannerResult | None = None
    async for item in stream_plan_utterance(deps, text):
        if isinstance(item, PlannerResult):
            result = item
    return result if result is not None else PlannerResult(kind="empty")


async def stream_plan_utterance(deps: PlannerDeps, text: str) -> AsyncIterator[str | PlannerResult]:
    """Plan in up to `MAX_PLAN_STEPS` model calls; yield reply sentences and a `PlannerResult`.

    Each step the model replies, acts, or reads a page. A reply ends the plan, with the handles
    it names shown to the user (`render_reply`). An action ends it once the gateway has run it.
    A read either tells the user at once (`then: show`) or gives the model the answer's handle
    for its next step (`then: use`), never the answer: the model plans with `$h1`, and the
    interpreter decides where that may go.

    Sentences are streamed as the model writes them while no handle exists; once one does, a
    reply is held back until its handles are filled in, so speech never reads `$h1` aloud.

    The conversation's earlier exchanges (`deps.history`) are given as a record in the user's
    turn (`user_turn`), after the fixed instructions, which stay the same for the prompt cache.
    """
    tools = public_tool_specs(deps.registry)
    messages: list[ChatMessage] = [
        ChatMessage(
            role=Role.SYSTEM,
            content=system_context_message(
                web=deps.reader is not None, search=deps.searcher is not None
            ),
        ),
        ChatMessage(
            role=Role.USER, content=user_turn(text, history=deps.history, opened=deps.opened)
        ),
    ]
    offered = (
        *tools,
        *((WEB_READ_SPEC,) if deps.reader is not None else ()),
        *((WEB_SEARCH_SPEC,) if deps.searcher is not None else ()),
    )
    context = CallContext(session=deps.session, data_class=DataClass.PERSONAL)
    marker = deps.marker
    for _ in range(MAX_PLAN_STEPS):
        request = ChatRequest(messages=tuple(messages), tools=offered, max_tokens=512)
        completion: Completion | None = None
        buffer = SentenceBuffer()
        streaming = len(deps.handles) == 0
        async for event in _reasoner(deps, request, context):
            if marker is not None:
                marker.mark(Stage.FIRST_MODEL_TEXT)
                marker = None
            if isinstance(event, TextDelta) and streaming:
                for sentence in buffer.push(event.text):
                    yield sentence
            elif isinstance(event, Completion):
                completion = event
        if completion is None:
            yield PlannerResult(kind="empty")
            return
        response = completion.response
        if not response.tool_calls:
            for sentence in buffer.flush():
                yield sentence
            planned = response.content.strip()
            content = render_reply(planned, store=deps.handles, policy=deps.flow_policy)
            yield (
                PlannerResult(
                    kind="reply",
                    text=content,
                    account=f'Orvane replied: "{_labelled(planned, deps.handles)}"',
                )
                if content
                else PlannerResult(kind="empty")
            )
            return
        call = response.tool_calls[0]
        if call.name in {WEB_READ, WEB_SEARCH}:
            step = await _lookup_step(call, deps, text)
            if isinstance(step, PlannerResult):
                yield step
                return
            messages += step
            continue
        outcome = await deps.gateway.execute(
            _invocation_from_call(call, deps),
            principal=deps.principal,
            since=deps.since,
            cause=deps.cause,
        )
        yield PlannerResult(kind="action", outcome=outcome)
        return
    yield PlannerResult(
        kind="reply", text=PLAN_TOO_LONG, account="Orvane could not finish that in a few steps."
    )


def _cloud_fallback_log_fields(failure: ModelError | EgressDeniedError) -> dict[str, object]:
    """Structured fields for a cloud failure before local fallback; never quotes secrets."""
    fields: dict[str, object] = {"reason": type(failure).__name__}
    if isinstance(failure, ModelUnavailableError) and failure.http_status is not None:
        fields["http_status"] = failure.http_status
    return fields


async def _reasoner(
    deps: PlannerDeps, request: ChatRequest, context: CallContext
) -> AsyncIterator[StreamEvent]:
    """Ask the reasoner: the user's cloud model when the router allows it, else the local one.

    A cloud call that fails, or that the egress gate refuses (it would carry data the route may
    not), falls back to the local model once; nothing is lost but time.
    """
    route = None
    if deps.cloud is not None and deps.cloud_client is not None:
        route = deps.cloud.route(requested=deps.cloud_requested, voice=deps.cloud_voice)
    if route is None or deps.cloud_client is None:
        async for event in deps.client.chat(Tier.REASONER, request, context):
            yield event
        return
    answered: list[StreamEvent] = []
    failed = False
    try:
        async for event in deps.cloud_client.chat(Tier.REASONER, request, context):
            answered.append(event)
    except (ModelError, EgressDeniedError) as failure:
        _log.warning("cloud.fell_back_to_local", **_cloud_fallback_log_fields(failure))
        failed = True
    if failed:
        async for event in deps.client.chat(Tier.REASONER, request, context):
            yield event
        return
    for event in answered:
        yield event


def cloud_request(text: str) -> tuple[str, bool]:
    """Split off a request for the cloud ("ask gemini ...", "ask the cloud: ...")."""
    found = CLOUD_PREFIX.match(text)
    if found is None:
        return text, False
    return text[found.end() :].strip() or text, True


async def _lookup_step(
    call: ToolCall, deps: PlannerDeps, text: str
) -> PlannerResult | list[ChatMessage]:
    """Carry out a read or search: the plan's result, or what the model learns for its next step.

    Offline with nothing saved, the answer comes from the model's own knowledge, marked as
    possibly outdated. `show` (or nothing found) tells the user; `note` saves a note through the
    gateway; `use` returns the messages that give the model the answer's handle.
    """
    try:
        answer = await _look_up(call, deps, request=text)
    except SearchError as failure:
        if not failure.offline:
            raise
        offline = await _offline_answer(deps, text)
        return PlannerResult(
            kind="reply",
            text=offline,
            account=f'Orvane could not reach the web and answered from memory: "{offline}"',
        )
    looked = _looked_up(call, deps.handles)
    if answer.then == "show" or not answer.answered:
        account = (
            f"Orvane {looked} and showed the user the answer."
            if answer.answered
            else f"Orvane {looked}, but it did not have the answer."
        )
        return PlannerResult(
            kind="reply",
            text=render(answer, store=deps.handles, policy=deps.flow_policy),
            account=account,
        )
    if answer.then == "note":
        outcome = await deps.gateway.execute(
            _invocation_from_call(_note_call(answer), deps),
            principal=deps.principal,
            since=deps.since,
            cause=deps.cause,
        )
        return PlannerResult(
            kind="action",
            outcome=outcome,
            account=f"Orvane {looked} and saved the answer as a note.",
        )
    return [
        ChatMessage(role=Role.ASSISTANT, content="", tool_calls=(call,)),
        ChatMessage(role=Role.TOOL, content=_handle_result(answer), tool_name=call.name),
    ]


def _note_call(answer: WebAnswer) -> ToolCall:
    """Save a read answer as a note, by handle: the interpreter and gateway decide as for any call.

    Reading and saving is one planner step because a small model plans it reliably that way;
    as two steps it often claimed the note was saved without calling the tool (live tests).
    """
    title = answer.note_title or DEFAULT_NOTE_TITLE
    return ToolCall(name="notes.create", arguments={"title": title, "body": answer.handle})


def _handle_result(answer: WebAnswer) -> str:
    """What the model learns from a read it will use: the handle and its label, not the answer."""
    if not answer.answered:
        return (
            f"{answer.handle} is empty: the page does not contain what was asked. Nothing was "
            "saved or done. Tell the user that the page does not say, and do nothing else."
        )
    ref = answer.handle
    # Worded for a small model: it must be told plainly that nothing has happened yet, or it
    # tends to reply that it saved the answer instead of calling the tool (seen in live tests).
    return (
        f"Read done. The page's answer is stored as {ref}; you cannot see its text. Nothing else "
        "has happened yet. If the user asked you to do something with it, call that tool now "
        f'with {ref} as the whole argument (for example notes.create with body "{ref}"). '
        f"Otherwise reply and write {ref} where the answer belongs."
    )


async def router_reply(client: ModelClient, *, session: SessionId, text: str) -> str:
    """Ask the router tier for a short answer (fallback when reasoner is disabled)."""
    request = ChatRequest(
        messages=(
            ChatMessage(role=Role.SYSTEM, content=system_context_message()),
            ChatMessage(role=Role.USER, content=user_turn(text)),
        ),
        max_tokens=256,
    )
    context = CallContext(session=session, data_class=DataClass.PERSONAL)
    parts: list[str] = []
    async for event in client.chat(Tier.ROUTER, request, context):
        if isinstance(event, TextDelta):
            parts.append(event.text)
    return "".join(parts).strip()


async def _look_up(call: ToolCall, deps: PlannerDeps, *, request: str) -> WebAnswer:
    """Read a page or search the web, keeping the answer as a handle the model never reads.

    Without a question from the model, the user's own words (`request`, trusted) are the
    question, so a read keeps the passages about what they asked rather than the page's opening.

    Raises:
        StoppedError, SafeModeError: A stop came first, or safe mode is on.
        FlowDeniedError, UnknownHandleError, HandleInterpolationError: As `interpret_operation`.
        InvalidArgumentsError, EgressDeniedError, FetchError, ModelError: As `WebReader.read`.
        SearchError: As `WebSearcher.search`.
        UnknownToolError: The model named a lookup that is not offered.
    """
    await deps.gateway.brake.admit(since=deps.since, undo=False)
    raw = dict(call.arguments) if isinstance(call.arguments, dict) else {}
    if call.name == WEB_SEARCH and deps.searcher is not None:
        arguments = interpret_operation(
            WEB_SEARCH, raw, sinks=WEB_SEARCH_SINKS, store=deps.handles, policy=deps.flow_policy
        )
        return await deps.searcher.search(
            arguments, store=deps.handles, session=deps.session, request=request
        )
    if call.name != WEB_READ or deps.reader is None:
        raise UnknownToolError("that lookup is not available")
    if not raw.get("question"):
        raw["question"] = request[:MAX_QUESTION_CHARS]
    arguments = interpret_operation(
        WEB_READ, raw, sinks=WEB_READ_SINKS, store=deps.handles, policy=deps.flow_policy
    )
    return await deps.reader.read(arguments, store=deps.handles, session=deps.session)


def _labelled(text: str, store: HandleStore) -> str:
    """`text` with each handle named by Orvane's label for it, never filled in.

    A later request has new handles, so `$h1` would mean something else there; the label says
    what it was, and is Orvane's own words.
    """

    def label(found: re.Match[str]) -> str:
        try:
            return f"[{store.resolve(found.group(0)).label}]"
        except UnknownHandleError:
            return "[an answer I was not shown]"

    return HANDLE_REFERENCE.sub(label, text)


def _looked_up(call: ToolCall, store: HandleStore) -> str:
    """What a read or search was, in Orvane's words: the query or address the planner wrote."""
    if call.name == WEB_SEARCH:
        query = _labelled(str(call.arguments.get("query", "")), store)
        return f'searched the web for "{query}"'
    url = _labelled(str(call.arguments.get("url", "")), store)
    return f"read the page {url}"


async def _offline_answer(deps: PlannerDeps, text: str) -> str:
    """Answer from the model's own knowledge when the web is unreachable, and say so.

    The warning is Orvane's, appended after the model's words, so it never depends on the model
    remembering to give it.
    """
    request = ChatRequest(
        messages=(
            ChatMessage(role=Role.SYSTEM, content=OFFLINE_INSTRUCTIONS),
            ChatMessage(role=Role.USER, content=user_turn(text)),
        ),
        max_tokens=200,
    )
    context = CallContext(session=deps.session, data_class=DataClass.PERSONAL)
    parts = [
        event.text
        async for event in deps.client.chat(Tier.REASONER, request, context)
        if isinstance(event, TextDelta)
    ]
    answer = "".join(parts).strip() or "I can't look that up right now."
    return f"{answer} {OFFLINE_NOTE}"


def _invocation_from_call(call: ToolCall, deps: PlannerDeps) -> ToolInvocation:
    """Interpret the model's call: resolve its handles where the flow policy lets them go.

    Raises:
        UnknownHandleError, HandleInterpolationError, FlowDeniedError: As `interpret`.
    """
    args = dict(call.arguments) if isinstance(call.arguments, dict) else {}
    return interpret(
        call.name, args, store=deps.handles, registry=deps.registry, policy=deps.flow_policy
    )
