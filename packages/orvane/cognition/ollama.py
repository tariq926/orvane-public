"""The local Ollama runtime as a `ModelBackend`: `POST /api/chat`, newline-delimited JSON stream.

Wire format verified against Ollama 0.30.7. The runtime's output is untrusted, because any local
process can listen on its port: responses must be uncompressed, lines are split here in linear time
with a size cap, every line is parsed strictly (no duplicate keys, no non-finite numbers), and
runtime error text is never propagated, since it can echo request content. Errors are raised outside
`except` blocks so they carry no chained exception that could hold the prompt or the answer.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from typing import Final, Literal, NoReturn, final

import httpx
from pydantic import BaseModel, ConfigDict, JsonValue

from orvane.cognition.backend import RuntimeGuard, StreamChunk
from orvane.cognition.errors import (
    ModelError,
    ModelNotInstalledError,
    ModelProtocolError,
    ModelTimeoutError,
    ModelUnavailableError,
)
from orvane.cognition.messages import (
    ChatMessage,
    ChatRequest,
    JsonObject,
    StopReason,
    Text,
    ToolCall,
    ToolName,
    ToolSpec,
)
from orvane.cognition.tiers import KeepAlive, OllamaSettings, TierSettings
from orvane.glassbox.egress_gate import Purpose, async_network
from orvane.kernel.canonical import canonical_json

MAX_LINE_BYTES: Final = 1 << 20
"""Longest stream line accepted; a line carries one token or one set of tool calls."""

CHAT_PATH: Final = "/api/chat"

DEFAULT_TIMEOUT: Final = httpx.Timeout(connect=2.0, read=120.0, write=10.0, pool=5.0)
"""Connecting is local and fast; the read timeout is per chunk and covers loading a model."""

_STOP_REASONS: Final = {"stop": StopReason.STOP, "length": StopReason.LENGTH}

_MALFORMED: Final = "the model runtime sent a malformed line"

_REQUEST_HEADERS: Final = {
    "Accept": "application/x-ndjson",
    "Accept-Encoding": "identity",
    "Content-Type": "application/json",
}
"""Compression is refused: decompressing would multiply every read before the line cap applies."""


def chat_body(
    backend: OllamaSettings,
    tier: TierSettings,
    request: ChatRequest,
    *,
    keep_alive: KeepAlive | None = None,
    response_format: Mapping[str, JsonValue] | None = None,
) -> dict[str, JsonValue]:
    """Build the wire body of one chat call; this exact value is also what gets recorded.

    Args:
        backend: Runtime settings.
        tier: The tier's model and sampling settings.
        request: The conversation, tools and answer bound.
        keep_alive: Override for the backend keep-alive (battery-aware scheduler); defaults to
            `backend.keep_alive`.
        response_format: JSON schema the answer must follow, or `None` for free text.
    """
    body: dict[str, JsonValue] = {
        "model": tier.model,
        "messages": [_wire_message(message) for message in request.messages],
        "stream": True,
        "keep_alive": keep_alive if keep_alive is not None else backend.keep_alive,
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


@final
class OllamaHttpClient(httpx.AsyncClient):
    """The runtime's HTTP client: guarded, through the egress gate, with no redirects.

    It is its own type, required by `OllamaBackend`, and cannot be built without a guard, so no
    request reaches the runtime unchecked.
    """

    def __init__(
        self,
        settings: OllamaSettings,
        *,
        guard: RuntimeGuard,
        timeout: httpx.Timeout = DEFAULT_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Build the client.

        Args:
            settings: Runtime settings; the URL is already known to be loopback.
            guard: Verified before every request the client sends, so nothing reaches a runtime
                it refuses, whichever code sends it.
            timeout: Connection, per-chunk read, write and pool timeouts.
            transport: Replaces the network, for tests; it is gated and guarded all the same.
        """
        network = async_network(Purpose.LOCAL_MODEL, transport=transport)
        super().__init__(
            base_url=settings.base_url,
            timeout=timeout,
            trust_env=False,
            follow_redirects=False,
            transport=_GuardedTransport(network, guard, origin=settings.origin),
        )


class _GuardedTransport(httpx.AsyncBaseTransport):
    """Sends only to the runtime the guard checks, and only after the guard accepts it."""

    def __init__(
        self, inner: httpx.AsyncBaseTransport, guard: RuntimeGuard, *, origin: tuple[str, str, int]
    ) -> None:
        self._inner = inner
        self._guard = guard
        self._origin = origin

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if (url.scheme, url.host, url.port or _HTTP_PORT) != self._origin:
            raise ModelProtocolError("requests may only go to the configured model runtime")
        await self._guard.verify()
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


_HTTP_PORT: Final = 80


class OllamaBackend:
    """Streams chat answers from the local runtime."""

    def __init__(self, http: OllamaHttpClient) -> None:
        """Use `http`; the caller owns and closes it.

        Raises:
            TypeError: If `http` is any other client, which would not be guarded.
        """
        if not isinstance(http, OllamaHttpClient):
            raise TypeError("the Ollama backend needs an OllamaHttpClient, which is guarded")
        self._http = http

    async def stream(self, body: Mapping[str, JsonValue]) -> AsyncGenerator[StreamChunk, None]:
        """Stream the answer to `body`; the last chunk has a stop reason.

        The body is sent as canonical JSON, the same bytes the Ledger records.

        Raises:
            ModelRuntimeUntrustedError: If the guard refuses the runtime; nothing is sent.
            ModelUnavailableError: If nothing listens on the runtime's port, it cannot be
                reached, or the connection fails.
            ModelTimeoutError: If connecting or the next chunk takes too long.
            ModelNotInstalledError: If the runtime answers 404 to the chat endpoint.
            ModelProtocolError: If `body` is not canonical JSON, or for any other status, a
                compressed or unreadable response, an error line, a malformed or oversized line,
                or a stream that ends before its last chunk.
        """
        content = _encode_body(body)
        failure: ModelError
        try:
            async with self._http.stream(
                "POST", CHAT_PATH, content=content, headers=_REQUEST_HEADERS
            ) as response:
                _check_response(response)
                async for line in _lines(response.aiter_raw()):
                    chunk = _parse_line(line)
                    yield chunk
                    if chunk.stop_reason is not None:
                        return
            failure = ModelProtocolError("the answer stream ended before it was complete")
        except httpx.TimeoutException:
            failure = ModelTimeoutError("the model runtime did not answer in time")
        except httpx.TransportError:
            failure = ModelUnavailableError("the model runtime cannot be reached")
        except httpx.HTTPError:
            failure = ModelProtocolError("the model runtime sent an unreadable response")
        raise failure


def _encode_body(body: Mapping[str, JsonValue]) -> bytes:
    failure: ModelProtocolError
    try:
        return canonical_json(dict(body))
    except (TypeError, ValueError):
        failure = ModelProtocolError("the request is not representable as canonical JSON")
    raise failure


def _check_response(response: httpx.Response) -> None:
    status = response.status_code
    if status == httpx.codes.NOT_FOUND:
        raise ModelNotInstalledError(
            "the model runtime has no such model, or is not an Ollama runtime"
        )
    if status != httpx.codes.OK:
        raise ModelProtocolError(f"the model runtime answered with HTTP status {status}")
    if response.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
        raise ModelProtocolError("the model runtime sent a compressed response")


async def _lines(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    """Split a byte stream into non-empty lines of at most `MAX_LINE_BYTES`.

    Only incoming chunks are ever searched; the partial line is only appended to and copied out
    once when it ends. Cost is therefore linear in the stream however it is chunked, so a
    runtime dripping one byte at a time cannot force quadratic rescanning, and the partial line
    never exceeds `MAX_LINE_BYTES`.
    """
    partial = bytearray()
    async for chunk in chunks:
        *ended, rest = chunk.split(b"\n")
        for piece in ended:
            _append_within_limit(partial, piece)
            line = bytes(partial)
            partial.clear()
            if line.strip():
                yield line
        _append_within_limit(partial, rest)
    line = bytes(partial)
    if line.strip():
        yield line


def _append_within_limit(partial: bytearray, piece: bytes) -> None:
    if len(partial) + len(piece) > MAX_LINE_BYTES:
        raise ModelProtocolError("the model runtime sent an oversized line")
    partial += piece


class _WireFunction(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    name: ToolName
    arguments: JsonObject


class _WireToolCall(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    function: _WireFunction


class _WireMessage(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True)

    role: Literal["assistant"]
    content: Text = ""
    tool_calls: list[_WireToolCall] = []


class _WireChunk(BaseModel):
    """One stream line. Unknown fields (timings, model, creation time) are ignored."""

    model_config = ConfigDict(frozen=True, strict=True)

    message: _WireMessage | None = None
    done: bool | None = None
    done_reason: str | None = None
    error: JsonValue = None


def _refuse_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    document = dict(pairs)
    if len(document) != len(pairs):
        raise ValueError("duplicate key")
    return document


def _refuse_constant(_name: str) -> NoReturn:
    raise ValueError("non-finite number")


def _decode_line(line: bytes) -> _WireChunk:
    """Decode one line strictly.

    JSON, UTF-8 and validation failures are `ValueError`; nesting too deep for the decoder is
    `RecursionError`.
    """
    document = json.loads(
        line, object_pairs_hook=_refuse_duplicate_keys, parse_constant=_refuse_constant
    )
    return _WireChunk.model_validate(document)


def _parse_line(line: bytes) -> StreamChunk:
    """Parse one stream line, refusing anything outside the protocol without quoting it."""
    try:
        wire = _decode_line(line)
    except (ValueError, RecursionError):
        wire = None
    if wire is None:
        raise ModelProtocolError(_MALFORMED)
    if wire.error is not None:
        raise ModelProtocolError("the model runtime reported an error")
    if wire.done is None:
        raise ModelProtocolError(_MALFORMED)
    message = wire.message or _WireMessage(role="assistant")
    calls = tuple(
        ToolCall(name=call.function.name, arguments=call.function.arguments)
        for call in message.tool_calls
    )
    if not wire.done:
        return StreamChunk(message.content, calls)
    stop_reason = _STOP_REASONS.get(wire.done_reason or "")
    if stop_reason is None:
        raise ModelProtocolError("the model runtime stopped for an unknown reason")
    return StreamChunk(message.content, calls, stop_reason)
