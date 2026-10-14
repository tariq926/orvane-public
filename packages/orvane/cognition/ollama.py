"""The local Ollama runtime as a `ModelBackend`: `POST /api/chat`, newline-delimited JSON stream.

Wire format verified against Ollama 0.30.7. The runtime's output is untrusted: lines are split
here with a size cap rather than by the HTTP library, every line is parsed strictly, and runtime
error text is never propagated, since it can echo request content.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from typing import Final, Literal

import httpx
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from orvane.cognition.backend import StreamChunk
from orvane.cognition.errors import (
    ModelNotInstalledError,
    ModelProtocolError,
    ModelTimeoutError,
    ModelUnavailableError,
)
from orvane.cognition.messages import ChatMessage, ChatRequest, StopReason, ToolCall, ToolSpec
from orvane.cognition.tiers import OllamaSettings, TierSettings

MAX_LINE_BYTES: Final = 1 << 20
"""Longest stream line accepted; a line carries one token or one set of tool calls."""

CHAT_PATH: Final = "/api/chat"

DEFAULT_TIMEOUT: Final = httpx.Timeout(connect=2.0, read=120.0, write=10.0, pool=5.0)
"""Connecting is local and fast; the read timeout is per chunk and covers loading a model."""

_STOP_REASONS: Final = {"stop": StopReason.STOP, "length": StopReason.LENGTH}


def chat_body(
    backend: OllamaSettings,
    tier: TierSettings,
    request: ChatRequest,
    *,
    response_format: Mapping[str, JsonValue] | None = None,
) -> dict[str, JsonValue]:
    """Build the wire body of one chat call; this exact value is also what gets recorded.

    Args:
        backend: Runtime settings.
        tier: The tier's model and sampling settings.
        request: The conversation, tools and answer bound.
        response_format: JSON schema the answer must follow, or `None` for free text.
    """
    body: dict[str, JsonValue] = {
        "model": tier.model,
        "messages": [_wire_message(message) for message in request.messages],
        "stream": True,
        "keep_alive": backend.keep_alive,
        "options": {
            "temperature": tier.temperature,
            "num_ctx": tier.num_ctx,
            "num_predict": request.max_tokens,
        },
    }
    if request.tools:
        body["tools"] = [_wire_tool(tool) for tool in request.tools]
    if response_format is not None:
        body["format"] = dict(response_format)
    return body


def _wire_message(message: ChatMessage) -> dict[str, JsonValue]:
    wire: dict[str, JsonValue] = {"role": message.role.value, "content": message.content}
    if message.tool_calls:
        wire["tool_calls"] = [
            {"function": {"name": call.name, "arguments": dict(call.arguments)}}
            for call in message.tool_calls
        ]
    if message.tool_name is not None:
        wire["tool_name"] = message.tool_name
    return wire


def _wire_tool(tool: ToolSpec) -> dict[str, JsonValue]:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": dict(tool.parameters),
        },
    }


def ollama_http_client(
    settings: OllamaSettings,
    *,
    timeout: httpx.Timeout = DEFAULT_TIMEOUT,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """Build the HTTP client for the runtime: no proxies from the environment, no redirects.

    Args:
        settings: Runtime settings; the URL is already known to be loopback.
        timeout: Connection, per-chunk read, write and pool timeouts.
        transport: Replaces the network, for tests.
    """
    return httpx.AsyncClient(
        base_url=settings.base_url,
        timeout=timeout,
        trust_env=False,
        follow_redirects=False,
        transport=transport,
    )


class OllamaBackend:
    """Streams chat answers from the local runtime."""

    def __init__(self, http: httpx.AsyncClient) -> None:
        """Use `http`, built by `ollama_http_client`; the caller owns and closes it."""
        self._http = http

    async def stream(self, body: Mapping[str, JsonValue]) -> AsyncGenerator[StreamChunk, None]:
        """Stream the answer to `body`; the last chunk has a stop reason.

        Raises:
            ModelUnavailableError: If the runtime cannot be reached or the connection fails.
            ModelTimeoutError: If connecting or the next chunk takes too long.
            ModelNotInstalledError: If the runtime does not have the requested model.
            ModelProtocolError: For any other status, an error line, a malformed or oversized
                line, or a stream that ends before its last chunk.
        """
        try:
            async with self._http.stream("POST", CHAT_PATH, json=dict(body)) as response:
                _check_status(response.status_code)
                async for line in _lines(response.aiter_bytes()):
                    chunk = _parse_line(line)
                    yield chunk
                    if chunk.stop_reason is not None:
                        return
        except httpx.TimeoutException:
            raise ModelTimeoutError("the model runtime did not answer in time") from None
        except httpx.TransportError:
            raise ModelUnavailableError("the model runtime cannot be reached") from None
        raise ModelProtocolError("the answer stream ended before it was complete")


def _check_status(status: int) -> None:
    if status == httpx.codes.NOT_FOUND:
        raise ModelNotInstalledError("the model runtime does not have the requested model")
    if status != httpx.codes.OK:
        raise ModelProtocolError(f"the model runtime answered with HTTP status {status}")


async def _lines(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Split a byte stream into non-empty lines of at most `MAX_LINE_BYTES`."""
    pending = b""
    async for chunk in chunks:
        pending += chunk
        *complete, pending = pending.split(b"\n")
        for line in complete:
            if len(line) > MAX_LINE_BYTES:
                raise ModelProtocolError("the model runtime sent an oversized line")
            if line.strip():
                yield line
        if len(pending) > MAX_LINE_BYTES:
            raise ModelProtocolError("the model runtime sent an oversized line")
    if pending.strip():
        yield pending


class _WireFunction(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    name: str
    arguments: dict[str, JsonValue]


class _WireToolCall(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    function: _WireFunction


class _WireMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    role: Literal["assistant"]
    content: str = ""
    tool_calls: tuple[_WireToolCall, ...] = ()


class _WireChunk(BaseModel):
    """One stream line. Unknown fields (timings, model, creation time) are ignored."""

    model_config = ConfigDict(frozen=True, strict=True)

    message: _WireMessage | None = None
    done: bool | None = None
    done_reason: str | None = None
    error: JsonValue = None


def _parse_line(line: bytes) -> StreamChunk:
    """Parse one stream line, refusing anything outside the protocol without quoting it."""
    try:
        wire = _WireChunk.model_validate_json(line)
        if wire.error is not None:
            raise ModelProtocolError("the model runtime reported an error")
        if wire.done is None:
            raise ModelProtocolError("the model runtime sent a malformed line")
        message = wire.message or _WireMessage(role="assistant")
        calls = tuple(
            ToolCall(name=call.function.name, arguments=call.function.arguments)
            for call in message.tool_calls
        )
    except ValidationError:
        raise ModelProtocolError("the model runtime sent a malformed line") from None
    if not wire.done:
        return StreamChunk(message.content, calls)
    stop_reason = _STOP_REASONS.get(wire.done_reason or "")
    if stop_reason is None:
        raise ModelProtocolError("the model runtime stopped for an unknown reason")
    return StreamChunk(message.content, calls, stop_reason)
