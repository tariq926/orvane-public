"""The one way Orvane calls a model: by tier, streamed, timed and recorded (blueprint U3, ADR 0006).

`chat` serves the router, reasoner and deep tiers. The quarantine tier is reachable only through
`extract`, which sends no tools and returns nothing but a validated instance of the caller's
output model, so untrusted content can never come back as free text or tool calls.

Every completed call is recorded as `model.call` by the tier's own writer, with the exact wire body
as the request, so `ReplayBackend` can re-run the session without a model. A stream its caller
abandons is not recorded: no answer reached the planner.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import aclosing
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, TypeAlias, TypeVar

from pydantic import BaseModel, JsonValue, ValidationError

from orvane.cognition.backend import ModelBackend
from orvane.cognition.errors import ModelError, ModelOutputError, ModelProtocolError
from orvane.cognition.messages import (
    ChatRequest,
    ExtractionRequest,
    ModelResponse,
    StopReason,
    ToolCall,
)
from orvane.cognition.ollama import chat_body
from orvane.cognition.tiers import DisabledTier, ModelsConfig, Tier
from orvane.common.clock import MonotonicClock
from orvane.kernel.data_classes import DataClass
from orvane.kernel.event_types import MODEL_CALL_EVENT_TYPE, ModelCall
from orvane.kernel.events import EventDraft, EventId, SessionId
from orvane.kernel.writer import EventWriter

MAX_RESPONSE_CHARS: Final = 1 << 20
"""Longest answer accepted, whatever `max_tokens` the runtime honours."""

MAX_TOOL_CALLS: Final = 32
"""Most tool calls one answer may carry."""

OutputT = TypeVar("OutputT", bound=BaseModel)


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

    def __init__(
        self,
        *,
        config: ModelsConfig,
        backend: ModelBackend,
        clock: MonotonicClock,
        writers: Mapping[Tier, EventWriter],
    ) -> None:
        """Wire the client.

        Args:
            config: Tier and runtime settings.
            backend: What answers: the live runtime or a recording.
            clock: Measures time to first token and total time.
            writers: One writer per enabled tier, each bound to that tier's actor.

        Raises:
            ValueError: If an enabled tier has no writer, or a writer is bound to another actor;
                checked here so miswiring fails at startup.
        """
        for tier in Tier:
            writer = writers.get(tier)
            if writer is None and isinstance(config.tiers[tier], DisabledTier):
                continue
            if writer is None or writer.actor != tier.actor:
                raise ValueError(f"the {tier.value} tier needs a writer bound to {tier.actor}")
        self._config: Final = config
        self._backend: Final = backend
        self._clock: Final = clock
        self._writers: Final = MappingProxyType(dict(writers))

    def chat(
        self, tier: Tier, request: ChatRequest, context: CallContext
    ) -> AsyncGenerator[StreamEvent, None]:
        """Stream an answer from `tier`: text deltas, then the recorded completion.

        Checks run when called, before iteration starts.

        Raises:
            ValueError: If `tier` is the quarantine tier; use `extract`.
            TierDisabledError: If the tier has no model.

        The stream raises `ModelError` subclasses for runtime failures, and
        `ReplayDivergenceError` when replaying a session that asks something different.
        """
        if tier is Tier.QUARANTINE:
            raise ValueError("the quarantine tier is reached only through extract")
        body = chat_body(self._config.backend, self._config.settings(tier), request)
        return self._run(tier, body, context)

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

        The output model's JSON schema constrains generation, and the answer is validated
        against the model again, strictly and refusing undeclared fields at every level whatever
        the model's own `extra` setting, so nothing the caller did not ask for comes back.

        Raises:
            TierDisabledError: If the quarantine tier has no model.
            ModelOutputError: If the answer was cut short, asked for tools, or does not match
                `output`.
            ModelError: For runtime failures, as in `chat`.
        """
        body = chat_body(
            self._config.backend,
            self._config.settings(Tier.QUARANTINE),
            ChatRequest(messages=request.messages, max_tokens=request.max_tokens),
            response_format=output.model_json_schema(),
        )
        response = (await _completion(self._run(Tier.QUARANTINE, body, context))).response
        if response.stop_reason is StopReason.LENGTH:
            raise ModelOutputError("the quarantine answer was cut short")
        if response.tool_calls:
            raise ModelOutputError("the quarantine answer asked for tools")
        try:
            return output.model_validate_json(response.content, strict=True, extra="forbid")
        except ValidationError:
            raise ModelOutputError(
                f"the quarantine answer does not match {output.__name__}"
            ) from None

    async def _run(
        self, tier: Tier, body: dict[str, JsonValue], context: CallContext
    ) -> AsyncGenerator[StreamEvent, None]:
        started = self._clock.monotonic_ns()
        first_token_ns: int | None = None
        parts: list[str] = []
        calls: list[ToolCall] = []
        chars = 0
        stop_reason: StopReason | None = None
        try:
            async with aclosing(self._backend.stream(body)) as chunks:
                async for chunk in chunks:
                    if first_token_ns is None and (chunk.content or chunk.tool_calls):
                        first_token_ns = self._clock.monotonic_ns() - started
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
            raise type(err)(f"{tier.value} tier: {err}") from None
        timing = CallTiming(first_token_ns, self._clock.monotonic_ns() - started)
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
        )
        await self._writers[tier].append(draft)


async def _completion(events: AsyncGenerator[StreamEvent, None]) -> Completion:
    """Drain a stream and return its completion, which is always the last event."""
    async with aclosing(events) as stream:
        async for event in stream:
            if isinstance(event, Completion):
                return event
    raise ModelProtocolError("the answer stream ended before it was complete")
