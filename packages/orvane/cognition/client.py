"""The one way Orvane calls a model: by tier, streamed, timed and recorded (blueprint U3, ADR 0006).

`chat` serves the router, reasoner and deep tiers; its requests have no way to hold untrusted
content (invariant 2). The quarantine tier is reachable only through `extract`, whose request
carries the untrusted parts it reads, sends no tools, and returns nothing but a validated, closed
and bounded `QuarantineOutput`. The taint recorded with a call is inferred from those parts, never
declared by the caller.

Every completed call is recorded as `model.call` by the tier's own writer, with the exact wire body
as the request, so `ReplayBackend` can re-run the session without a model. The record is written
once the answer is complete and before it is delivered: a stream abandoned earlier is not recorded,
and a caller cancelled while the record is being written may leave a record of an answer it never
received.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import aclosing
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType
from typing import Final, TypeAlias, TypeVar

from pydantic import JsonValue, ValidationError

from orvane.cognition.backend import ModelBackend
from orvane.cognition.errors import (
    ModelError,
    ModelOutputError,
    ModelProtocolError,
    ModelTimeoutError,
)
from orvane.cognition.messages import (
    ChatMessage,
    ChatRequest,
    ExtractionRequest,
    ModelResponse,
    Role,
    StopReason,
    ToolCall,
)
from orvane.cognition.ollama import chat_body
from orvane.cognition.outputs import QuarantineOutput, closed_schema
from orvane.cognition.scheduler import ModelScheduler
from orvane.cognition.tiers import DisabledTier, KeepAlive, ModelsConfig, Tier, TierSettings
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


@dataclass(frozen=True, slots=True)
class CallContext:
    """Why a call is made and how sensitive its prompt is.

    Attributes:
        session: The session the call belongs to; its record is forgotten with it.
        data_class: The most sensitive class of data in the prompt. It decides how long the
            record is kept, so it has no default. Secret data never goes into a prompt.
        caused_by: The event that prompted the call.
    """

    session: SessionId
    data_class: DataClass
    caused_by: EventId | None = None

    def __post_init__(self) -> None:
        """Refuse secret prompts before anything is sent.

        Raises:
            ValueError: If `data_class` is Secret (invariant 6).
        """
        if self.data_class is DataClass.SECRET:
            raise ValueError("secret data never goes into a prompt")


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

    def __init__(  # noqa: PLR0913
        # Keyword-only injected deps (config, backend, clock, writers) plus optional deadline and
        # scheduler; bundling them would only hide the wiring surface.
        self,
        *,
        config: ModelsConfig,
        backend: ModelBackend,
        clock: MonotonicClock,
        writers: Mapping[Tier, EventWriter],
        deadline: timedelta = DEFAULT_CALL_DEADLINE,
        scheduler: ModelScheduler | None = None,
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
            scheduler: When set, supplies battery-aware keep-alive and tier model overrides
                (feature 72); otherwise `config` is used as-is.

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
        self._scheduler: Final = scheduler

    def with_backend(self, backend: ModelBackend, *, model: str) -> ModelClient:
        """A sibling client whose reasoner is `model` through `backend` (the Cloud Router).

        It shares this client's clock, writers and deadline, so its calls are recorded the same
        way, under the model that really answered. Battery-aware scheduling stays local.
        """
        tiers = dict(self._config.tiers)
        reasoner = tiers[Tier.REASONER]
        if isinstance(reasoner, TierSettings):
            tiers[Tier.REASONER] = reasoner.model_copy(update={"model": model})
        return ModelClient(
            config=self._config.model_copy(update={"tiers": tiers}),
            backend=backend,
            clock=self._clock,
            writers=self._writers,
            deadline=timedelta(microseconds=self._deadline_ns // 1000),
        )

    def chat(
        self, tier: Tier, request: ChatRequest, context: CallContext
    ) -> AsyncGenerator[StreamEvent, None]:
        """Stream an answer from `tier`: text deltas, then the recorded completion.

        The checks below run when `chat` is called, before iteration starts. Iterating raises
        `ModelError` subclasses for runtime failures, `ModelTimeoutError` when the call outlasts
        its deadline, `ModelProtocolError` when the answer calls a tool that was not offered, and
        `ReplayDivergenceError` when replaying a session that asks something different.

        Raises:
            ValueError: If `tier` is the quarantine tier (use `extract`).
            TierDisabledError: If the tier has no model.
        """
        if tier is Tier.QUARANTINE:
            raise ValueError("the quarantine tier is reached only through extract")
        body = chat_body(
            self._config.backend,
            self._tier_settings(tier),
            request,
            keep_alive=self._keep_alive(),
        )
        offered = frozenset(tool.name for tool in request.tools)
        return self._run(tier, body, context, offered, taint=frozenset())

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
        level, so nothing the caller did not ask for comes back. The call is recorded with the
        taint of every source in `request`.

        Raises:
            TypeError: If `output` is not a closed, bounded `QuarantineOutput`.
            TierDisabledError: If the quarantine tier has no model.
            ModelOutputError: If the answer was cut short or does not match `output`.
            ModelError: For runtime failures, as in `chat`; an answer that calls any tool is a
                `ModelProtocolError`, since none is offered.
        """
        schema = closed_schema(output)
        body = chat_body(
            self._config.backend,
            self._tier_settings(Tier.QUARANTINE),
            ChatRequest(messages=_quarantine_messages(request), max_tokens=request.max_tokens),
            keep_alive=self._keep_alive(),
            response_format=schema,
        )
        stream = self._run(Tier.QUARANTINE, body, context, offered=frozenset(), taint=request.taint)
        response = (await _completion(stream)).response
        if response.stop_reason is StopReason.LENGTH:
            raise ModelOutputError("the quarantine answer was cut short")
        try:
            return output.model_validate_json(response.content, strict=True, extra="forbid")
        except ValidationError:
            mismatch = f"the quarantine answer does not match {output.__name__}"
        raise ModelOutputError(mismatch)

    def _tier_settings(self, tier: Tier) -> TierSettings:
        """Effective settings for `tier`, including battery model swaps when scheduled."""
        if self._scheduler is not None:
            return self._scheduler.settings(tier)
        return self._config.settings(tier)

    def _keep_alive(self) -> KeepAlive:
        """Effective keep-alive for the next call."""
        if self._scheduler is not None:
            return self._scheduler.keep_alive()
        return self._config.backend.keep_alive

    async def _run(
        self,
        tier: Tier,
        body: dict[str, JsonValue],
        context: CallContext,
        offered: frozenset[str],
        *,
        taint: frozenset[TaintLabel],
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
        await self._record(tier, body, response, context, taint)
        yield Completion(response, timing)

    async def _record(
        self,
        tier: Tier,
        body: dict[str, JsonValue],
        response: ModelResponse,
        context: CallContext,
        taint: frozenset[TaintLabel],
    ) -> None:
        call = ModelCall(request=body, response=response.model_dump(mode="json"))
        draft = EventDraft(
            session=context.session,
            type=MODEL_CALL_EVENT_TYPE,
            data_class=context.data_class,
            payload=call.model_dump(mode="json"),
            caused_by=context.caused_by,
            taint=taint,
        )
        await self._writers[tier].append(draft)


def _quarantine_messages(request: ExtractionRequest) -> tuple[ChatMessage, ...]:
    """Build the quarantine tier's conversation: the only place untrusted text is unwrapped."""
    instructions = ChatMessage(role=Role.SYSTEM, content=request.instructions)
    parts = (
        ChatMessage(role=Role.USER, content=part.text_for_quarantine()) for part in request.content
    )
    closing = (
        () if request.closing is None else (ChatMessage(role=Role.SYSTEM, content=request.closing),)
    )
    return (instructions, *parts, *closing)


async def _completion(events: AsyncGenerator[StreamEvent, None]) -> Completion:
    """Drain a stream and return its completion, which is always the last event."""
    async with aclosing(events) as stream:
        async for event in stream:
            if isinstance(event, Completion):
                return event
    raise ModelProtocolError("the answer stream ended before it was complete")
