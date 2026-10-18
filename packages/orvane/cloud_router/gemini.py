"""Gemini through its REST API, as a model backend (Cloud Router, 4.7).

The model client builds the same chat request for every backend; this translates it into
Gemini's `generateContent` form and the answer back into one finished chunk. The key is read from
the keychain when needed and sent only as the `x-goog-api-key` header, never in a URL, and no
error quotes it. Requests go through the egress gate's cloud routes, which classify every body.
A blocked, empty or unreadable answer is a model error, so the caller can answer locally instead.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Final, final

import httpx
from pydantic import JsonValue

from orvane.cognition.backend import StreamChunk
from orvane.cognition.errors import ModelProtocolError, ModelUnavailableError
from orvane.cognition.messages import StopReason, ToolCall

API_BASE: Final = "https://generativelanguage.googleapis.com/v1beta"
_UNSUPPORTED_SCHEMA_KEYS: Final = frozenset({"additionalProperties", "$schema", "title"})
_STOPS: Final = {"STOP": StopReason.STOP, "MAX_TOKENS": StopReason.LENGTH}


@dataclass(frozen=True, slots=True)
class Usage:
    """Tokens one cloud call used, for the meter."""

    input_tokens: int
    output_tokens: int


@final
class GeminiBackend:
    """A `ModelBackend` that answers through Gemini."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        model: str,
        api_key: Callable[[], str],
        on_usage: Callable[[Usage], Awaitable[None]],
    ) -> None:
        """Call `model` with `client` (a gated cloud client); report tokens to `on_usage`.

        Args:
            client: The egress gate's `cloud_public` or `cloud_personal` client.
            model: The Gemini model, such as `gemini-3.5-flash`.
            api_key: Reads the key from the keychain when a call is made.
            on_usage: Told the tokens of each successful call.
        """
        self._client = client
        self._model = model
        self._api_key = api_key
        self._on_usage = on_usage

    async def aclose(self) -> None:
        """Close the cloud client."""
        await self._client.aclose()

    async def stream(self, body: Mapping[str, JsonValue]) -> AsyncGenerator[StreamChunk, None]:
        """Answer `body` through Gemini, as one finished chunk.

        Raises:
            ModelProtocolError: The request asks for structured output, or the answer is
                blocked, empty or not text and tool calls.
            ModelUnavailableError: Gemini could not be reached or refused the call.
        """
        if "format" in body:
            raise ModelProtocolError("structured output is never sent to the cloud")
        request = _request(body)
        failure: str | None = None
        try:
            response = await self._client.post(
                f"{API_BASE}/models/{self._model}:generateContent",
                json=request,
                headers={"x-goog-api-key": self._api_key()},
            )
        except httpx.HTTPError:
            failure = "the cloud model could not be reached"
        if failure is not None:
            # Raised outside the handler so it chains nothing.
            raise ModelUnavailableError(failure)
        if response.status_code >= httpx.codes.BAD_REQUEST:
            raise ModelUnavailableError(
                f"the cloud model refused the call ({response.status_code})",
                http_status=response.status_code,
            )
        chunk, usage = _answer(response)
        await self._on_usage(usage)
        yield chunk


def _request(body: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    messages = body.get("messages")
    system: list[str] = []
    contents: list[JsonValue] = []
    for message in messages if isinstance(messages, list) else []:
        if not isinstance(message, dict):
            continue
        role, text = message.get("role"), message.get("content")
        text = text if isinstance(text, str) else ""
        if role == "system":
            system.append(text)
        elif role == "user":
            contents.append({"role": "user", "parts": [{"text": text}]})
        elif role == "assistant":
            contents.append(
                {"role": "model", "parts": _model_parts(text, message.get("tool_calls"))}
            )
        elif role == "tool":
            name = message.get("tool_name")
            response: JsonValue = {"content": text}
            contents.append(
                {
                    "role": "user",
                    "parts": [{"functionResponse": {"name": name, "response": response}}],
                }
            )
    request: dict[str, JsonValue] = {"contents": contents}
    if system:
        request["systemInstruction"] = {"parts": [{"text": "\n\n".join(system)}]}
    declarations = _declarations(body.get("tools"))
    if declarations:
        request["tools"] = [{"functionDeclarations": declarations}]
    options = body.get("options")
    config: dict[str, JsonValue] = {}
    if isinstance(options, dict):
        if isinstance(options.get("temperature"), int | float):
            config["temperature"] = options["temperature"]
        if isinstance(options.get("num_predict"), int):
            config["maxOutputTokens"] = options["num_predict"]
    if config:
        request["generationConfig"] = config
    return request


def _model_parts(text: str, calls: JsonValue) -> list[JsonValue]:
    parts: list[JsonValue] = [{"text": text}] if text else []
    for call in calls if isinstance(calls, list) else []:
        function = call.get("function") if isinstance(call, dict) else None
        if isinstance(function, dict):
            parts.append(
                {"functionCall": {"name": function.get("name"), "args": function.get("arguments")}}
            )
    return parts


def _declarations(tools: JsonValue) -> list[JsonValue]:
    declared: list[JsonValue] = []
    for tool in tools if isinstance(tools, list) else []:
        function = tool.get("function") if isinstance(tool, dict) else None
        if isinstance(function, dict):
            declared.append(
                {
                    "name": function.get("name"),
                    "description": function.get("description"),
                    "parameters": _clean_schema(function.get("parameters")),
                }
            )
    return declared


def _clean_schema(schema: JsonValue) -> JsonValue:
    """Drop JSON-schema keywords Gemini's function declarations do not accept, at every level.

    The keys of `properties` are argument names, not keywords: an argument called "title" is
    kept (only its own schema is cleaned), or `required` would name a missing property and
    Gemini would refuse the whole request.
    """
    if isinstance(schema, dict):
        cleaned: dict[str, JsonValue] = {}
        for key, value in schema.items():
            if key in _UNSUPPORTED_SCHEMA_KEYS:
                continue
            if key == "properties" and isinstance(value, dict):
                cleaned[key] = {name: _clean_schema(nested) for name, nested in value.items()}
            else:
                cleaned[key] = _clean_schema(value)
        return cleaned
    if isinstance(schema, list):
        return [_clean_schema(item) for item in schema]
    return schema


def _answer(response: httpx.Response) -> tuple[StreamChunk, Usage]:
    """Read one answer: its text and tool calls, its stop reason and its token counts.

    Raises:
        ModelProtocolError: It is blocked, empty, or holds anything but text and tool calls.
    """
    try:
        body = response.json()
    except ValueError:
        body = None
    candidates = body.get("candidates") if isinstance(body, dict) else None
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
        raise ModelProtocolError("the cloud model gave no answer (it may have been blocked)")
    candidate = candidates[0]
    stop = _STOPS.get(str(candidate.get("finishReason")))
    content = candidate.get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if stop is None or not isinstance(parts, list) or not parts:
        raise ModelProtocolError("the cloud model's answer was blocked or empty")
    texts: list[str] = []
    calls: list[ToolCall] = []
    for part in parts:
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            texts.append(part["text"])
        elif isinstance(part, dict) and isinstance(part.get("functionCall"), dict):
            call = part["functionCall"]
            arguments = call.get("args") if isinstance(call.get("args"), dict) else {}
            calls.append(ToolCall(name=str(call.get("name")), arguments=arguments))
        else:
            raise ModelProtocolError("the cloud model answered with something other than text")
    usage = body.get("usageMetadata", {}) if isinstance(body, dict) else {}
    tokens = Usage(
        input_tokens=int(usage.get("promptTokenCount", 0)) if isinstance(usage, dict) else 0,
        output_tokens=int(usage.get("candidatesTokenCount", 0)) if isinstance(usage, dict) else 0,
    )
    return StreamChunk("".join(texts), tuple(calls), stop), tokens
