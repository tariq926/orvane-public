"""The one way Orvane calls a model: by tier, streamed, timed and recorded (blueprint U3, ADR 0006).

`chat` serves the router, reasoner and deep tiers, and refuses prompts built from untrusted content
(invariant 2). The quarantine tier is reachable only through `extract`, which must name the
untrusted sources it reads, sends no tools, and returns nothing but a validated, closed and bounded
`QuarantineOutput`.

Every completed call is recorded as `model.call` by the tier's own writer, with the exact wire body
as the request, so `ReplayBackend` can re-run the session without a model. The record is written
once the answer is complete and before it is delivered: a stream abandoned earlier is not recorded,
and a caller cancelled while the record is being written may leave a record of an answer it never
received.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import timedelta
from types import MappingProxyType
from typing import Final, TypeAlias, TypeVar

from pydantic import JsonValue, TypeAdapter, ValidationError

from orvane.cognition.backend import ModelBackend
from orvane.cognition.errors import (
    ModelError,
    ModelOutputError,
    ModelProtocolError,
    ModelTimeoutError,
)
from orvane.cognition.messages import (
    ChatRequest,
    ExtractionRequest,
    ModelResponse,
    StopReason,
    ToolCall,
)
from orvane.cognition.ollama import chat_body
from orvane.cognition.outputs import QuarantineOutput, closed_schema
from orvane.cognition.tiers import DisabledTier, ModelsConfig, Tier
from orvane.common.clock import MonotonicClock
from orvane.kernel.data_classes import DataClass
from orvane.kernel.event_types import MODEL_CALL_EVENT_TYPE, ModelCall
from orvane.kernel.events import EventDraft, EventId, SessionId, TaintLabel
from orvane.kernel.writer import EventWriter

MAX_RESPONSE_CHARS: Final = 1 << 20
"""Longest answer accepted, whatever `max_tokens` the runtime honours."""

MAX_TOOL_CALLS: Final = 32
"""Most tool calls one answer may carry."""

DEFAULT_CALL_DEADLINE: Final = timedelta(minutes=15)
"""Longest a call may stream, whatever the tier; the per-chunk read timeout bounds each gap."""

OutputT = TypeVar("OutputT", bound=QuarantineOutput)

_TAINT_LABELS: Final = TypeAdapter(frozenset[TaintLabel])


@dataclass(frozen=True, slots=True)
class CallContext:
    """Why a call is made and how sensitive its prompt is.

    Attributes:
        session: The session the call belongs to; its record is forgotten with it.
        data_class: The most sensitive class of data in the prompt. It decides how long the
            record is kept, so it has no default. Secret data never goes into a prompt.
        caused_by: The event that prompted the call.
        taint: The untrusted sources whose content is in the prompt, such as `untrusted:web`.
            Only `extract` accepts them, and it requires at least one.
    """

    session: SessionId
    data_class: DataClass
    caused_by: EventId | None = None
    taint: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        """Refuse secret prompts and malformed taint labels before anything is sent.

        Raises:
            ValueError: If `data_class` is Secret (invariant 6), or `taint` is not a frozenset of
                labels of the form `untrusted:<source>`.
        """
        if self.data_class is DataClass.SECRET:
            raise ValueError("secret data never goes into a prompt")
        try:
            _TAINT_LABELS.validate_python(self.taint, strict=True)
        except ValidationError:
            malformed = True
        else:
            malformed = False
        if malformed:
            raise ValueError("taint is a frozenset of untrusted:<source> labels")


@dataclass(frozen=True, slots=True)
class CallTiming:
    """How long a call took, from the injected monotonic clock.

    Attributes:
        first_token_ns: From sending to the first text or tool call; `None` if there was none.
        total_ns: From sending to the last chunk.
    """

    first_token_ns: int | None
    total_ns: int


@dataclass(frozen=True, slots=True)
class TextDelta:
    """Text the model added, in arrival order."""

    text: str


@dataclass(frozen=True, slots=True)
class Completion:
    """The complete answer, sent last, after it has been recorded."""

    response: ModelResponse
    timing: CallTiming


StreamEvent: TypeAlias = TextDelta | Completion


class ModelClient:
    """Calls models by tier for the rest of Orvane."""

    def __init__(
        self,
        *,
        config: ModelsConfig,
        backend: ModelBackend,
        clock: MonotonicClock,
        writers: Mapping[Tier, EventWriter],
        deadline: timedelta = DEFAULT_CALL_DEADLINE,
    ) -> None:
        """Wire the client.

        Args:
            config: Tier and runtime settings; the client keeps its own copy.
            backend: What answers: the live runtime or a recording.
            clock: Measures time to first token, total time and the deadline.
            writers: One writer per enabled tier, each bound to that tier's actor.
            deadline: Longest a call may stream before it fails as too slow. It is checked as
                each chunk arrives, so a silent backend is bounded by its own read timeout
                (`ollama.DEFAULT_TIMEOUT`), not by the deadline.

        Raises:
            ValueError: If an enabled tier has no writer, a writer is bound to another actor, or
                `deadline` is not positive; checked here so miswiring fails at startup.
        """
        for tier in Tier:
            writer = writers.get(tier)
            if writer is None and isinstance(config.tiers[tier], DisabledTier):
                continue
            if writer is None or writer.actor != tier.actor:
                raise ValueError(f"the {tier.value} tier needs a writer bound to {tier.actor}")
        if deadline <= timedelta(0):
            raise ValueError("the call deadline must be positive")
        self._config: Final = config.model_copy(deep=True)
        self._backend: Final = backend
        self._clock: Final = clock
        self._writers: Final = MappingProxyType(dict(writers))
        self._deadline_ns: Final = deadline // timedelta(microseconds=1) * 1000

    def chat(
        self, tier: Tier, request: ChatRequest, context: CallContext
    ) -> AsyncGenerator[StreamEvent, None]:
        """Stream an answer from `tier`: text deltas, then the recorded completion.

        The checks below run when `chat` is called, before iteration starts. Iterating raises
        `ModelError` subclasses for runtime failures, `ModelTimeoutError` when the call outlasts
        its deadline, `ModelProtocolError` when the answer calls a tool that was not offered, and
        `ReplayDivergenceError` when replaying a session that asks something different.

        Raises:
            ValueError: If `tier` is the quarantine tier (use `extract`), or `context` declares
                untrusted content (invariant 2: it never enters a prompt that can call tools).
            TierDisabledError: If the tier has no model.
        """
        if tier is Tier.QUARANTINE:
            raise ValueError("the quarantine tier is reached only through extract")
        if context.taint:
            raise ValueError("untrusted content is read only by the quarantine tier")
        body = chat_body(self._config.backend, self._config.settings(tier), request)
        offered = frozenset(tool.name for tool in request.tools)
        return self._run(tier, body, context, offered)

    async def complete(self, tier: Tier, request: ChatRequest, context: CallContext) -> Completion:
        """Return the complete answer from `tier`, without streaming.

        Raises:
            The same errors as `chat`.
        """
        return await _completion(self.chat(tier, request, context))

    async def extract(
        self, output: type[OutputT], request: ExtractionRequest, context: CallContext
    ) -> OutputT:
        """Have the quarantine tier read untrusted content and return a typed value.

        The output model's closed, bounded JSON schema constrains generation, and the answer is
        validated against the model again, strictly and refusing undeclared fields at every
        level, so nothing the caller did not ask for comes back.

        Raises:
            TypeError: If `output` is not a closed, bounded `QuarantineOutput`.
            ValueError: If `context` names no untrusted source.
            TierDisabledError: If the quarantine tier has no model.
            ModelOutputError: If the answer was cut short or does not match `output`.
            ModelError: For runtime failures, as in `chat`; an answer that calls any tool is a
                `ModelProtocolError`, since none is offered.
        """
        schema = closed_schema(output)
        if not context.taint:
            raise ValueError("extract must name the untrusted sources it reads")
        body = chat_body(
            self._config.backend,
            self._config.settings(Tier.QUARANTINE),
            ChatRequest(messages=request.messages, max_tokens=request.max_tokens),
            response_format=schema,
        )
        stream = self._run(Tier.QUARANTINE, body, context, offered=frozenset())
        response = (await _completion(stream)).response
        if response.stop_reason is StopReason.LENGTH:
            raise ModelOutputError("the quarantine answer was cut short")
        try:
            return output.model_validate_json(response.content, strict=True, extra="forbid")
        except ValidationError:
            mismatch = f"the quarantine answer does not match {output.__name__}"
        raise ModelOutputError(mismatch)

    async def _run(
        self,
        tier: Tier,
        body: dict[str, JsonValue],
        context: CallContext,
        offered: frozenset[str],
    ) -> AsyncGenerator[StreamEvent, None]:
        """Stream, check and time one call, then record it and yield its completion.

        Failures are re-raised outside the `except` block, naming the tier, so the error carries
        no chained exception.
        """
        started = self._clock.monotonic_ns()
        elapsed_ns = 0
        first_token_ns: int | None = None
        parts: list[str] = []
        calls: list[ToolCall] = []
        chars = 0
        stop_reason: StopReason | None = None
        failure: ModelError | None = None
        try:
            async with aclosing(self._backend.stream(body)) as chunks:
                async for chunk in chunks:
                    elapsed_ns = self._clock.monotonic_ns() - started
                    if elapsed_ns > self._deadline_ns:
                        raise ModelTimeoutError("the answer took longer than the call deadline")
                    if first_token_ns is None and (chunk.content or chunk.tool_calls):
                        first_token_ns = elapsed_ns
                    if any(call.name not in offered for call in chunk.tool_calls):
                        raise ModelProtocolError("the answer called a tool that was not offered")
                    chars += len(chunk.content)
                    calls.extend(chunk.tool_calls)
                    if chars > MAX_RESPONSE_CHARS or len(calls) > MAX_TOOL_CALLS:
                        raise ModelProtocolError("the answer exceeds Orvane's size limits")
                    if chunk.content:
                        parts.append(chunk.content)
                        yield TextDelta(chunk.content)
                    if chunk.stop_reason is not None:
                        stop_reason = chunk.stop_reason
                        break
            if stop_reason is None:
                raise ModelProtocolError("the answer stream ended before it was complete")
        except ModelError as err:
            failure = err.in_tier(tier.value)
        if failure is not None:
            raise failure
        timing = CallTiming(first_token_ns, elapsed_ns)
        response = ModelResponse(
            content="".join(parts), tool_calls=tuple(calls), stop_reason=stop_reason
        )
        await self._record(tier, body, response, context)
        yield Completion(response, timing)

    async def _record(
        self, tier: Tier, body: dict[str, JsonValue], response: ModelResponse, context: CallContext
    ) -> None:
        call = ModelCall(request=body, response=response.model_dump(mode="json"))
        draft = EventDraft(
            session=context.session,
            type=MODEL_CALL_EVENT_TYPE,
            data_class=context.data_class,
            payload=call.model_dump(mode="json"),
            caused_by=context.caused_by,
            taint=context.taint,
        )
        await self._writers[tier].append(draft)


async def _completion(events: AsyncGenerator[StreamEvent, None]) -> Completion:
    """Drain a stream and return its completion, which is always the last event."""
    async with aclosing(events) as stream:
        async for event in stream:
            if isinstance(event, Completion):
                return event
    raise ModelProtocolError("the answer stream ended before it was complete")
