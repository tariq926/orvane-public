"""The seam between the model client and whatever answers: the live runtime, or a recording.

A backend receives the exact wire body the client built and streams back chunks. Because the body
is also what gets recorded, replaying a session asks the recording the same question, compared as
canonical JSON, that the live runtime was asked.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Mapping
from dataclasses import dataclass
from typing import Protocol

from pydantic import JsonValue, ValidationError

from orvane.cognition.errors import ModelProtocolError
from orvane.cognition.messages import ModelResponse, StopReason, ToolCall
from orvane.kernel.replay import ReplayTape


@dataclass(frozen=True, slots=True)
class StreamChunk:
    """A piece of an answer.

    Attributes:
        content: Text added by this chunk, possibly empty.
        tool_calls: Tool calls completed in this chunk.
        stop_reason: Set on the last chunk only.
    """

    content: str
    tool_calls: tuple[ToolCall, ...] = ()
    stop_reason: StopReason | None = None


class RuntimeGuard(Protocol):
    """Decides, before each request, whether the model runtime may receive a prompt."""

    async def verify(self) -> None:
        """Return if the runtime may receive a prompt; raise a `ModelError` otherwise."""
        ...


class ModelBackend(Protocol):
    """Something that answers chat bodies."""

    def stream(self, body: Mapping[str, JsonValue]) -> AsyncGenerator[StreamChunk, None]:
        """Stream the answer to `body`; the last chunk has a stop reason.

        Raises:
            ModelError: For any failure to produce a complete answer.
        """
        ...


class ReplayBackend:
    """Answers from a recorded session instead of a model.

    Each body must match the next recorded request exactly; `ReplayDivergenceError` reports the
    first call that differs, which means the code or configuration changed what it asks.
    """

    def __init__(self, tape: ReplayTape) -> None:
        """Serve the calls on `tape` in order."""
        self._tape = tape

    async def stream(self, body: Mapping[str, JsonValue]) -> AsyncGenerator[StreamChunk, None]:
        """Yield the recorded answer to `body` as a single chunk.

        Raises:
            ReplayDivergenceError: If `body` is not the next recorded request.
            ModelProtocolError: If the recorded answer is not a model response.
        """
        recorded = self._tape.respond(dict(body))
        try:
            response = ModelResponse.model_validate_json(json.dumps(recorded), strict=True)
        except ValidationError:
            response = None
        if response is None:
            raise ModelProtocolError("the recorded answer is not a model response")
        yield StreamChunk(response.content, response.tool_calls, response.stop_reason)
