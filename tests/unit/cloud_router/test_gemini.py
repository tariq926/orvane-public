"""The Gemini backend: Orvane's chat requests in Gemini's format, and its answers back (4.7)."""

from __future__ import annotations

import json
from collections.abc import Sequence

import httpx
import pytest
from pydantic import JsonValue

from orvane.action.tool_specs import parameters_for
from orvane.cloud_router.gemini import GeminiBackend, Usage, _request
from orvane.cognition.backend import StreamChunk
from orvane.cognition.errors import ModelProtocolError, ModelUnavailableError
from orvane.cognition.messages import StopReason, ToolCall, ToolSpec
from orvane.glassbox.egress_gate import Purpose, async_client
from orvane.glassbox.public_tools import PUBLIC_TOOLS
from orvane_daemon.planner import WEB_READ_SPEC, WEB_SEARCH_SPEC

KEY = "AIza-test-key-0123456789abcdefghijklmnopqrstu"
BODY: dict[str, JsonValue] = {
    "model": "gemini-3.5-flash",
    "messages": [
        {"role": "system", "content": "You are Orvane."},
        {"role": "user", "content": "Make a folder called Work."},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"function": {"name": "web_read", "arguments": {"url": "https://a.example"}}}
            ],
        },
        {"role": "tool", "content": "$h1 is ready", "tool_name": "web_read"},
    ],
    "tools": [
        {
            "type": "function",
            "function": {
                "name": "files.create_folder",
                "description": "Create a folder.",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                    "additionalProperties": False,
                },
            },
        }
    ],
    "options": {"temperature": 0.3, "num_ctx": 16384, "num_predict": 256},
    "stream": True,
}


def _public(_host: str) -> Sequence[str]:
    return ["142.250.180.10"]


class _Gemini:
    def __init__(self, answer: dict[str, JsonValue], status: int = 200) -> None:
        self.answer = answer
        self.status = status
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        def respond(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return httpx.Response(self.status, json=self.answer)

        return httpx.MockTransport(respond)


def _answer(parts: list[dict[str, JsonValue]], finish: str = "STOP") -> dict[str, JsonValue]:
    return {
        "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": finish}],
        "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 30},
    }


def _backend(gemini: _Gemini, usage: list[Usage] | None = None) -> GeminiBackend:
    client = async_client(Purpose.CLOUD_PUBLIC, transport=gemini.transport(), resolver=_public)

    async def record(used: Usage) -> None:
        if usage is not None:
            usage.append(used)

    return GeminiBackend(client, model="gemini-3.5-flash", api_key=lambda: KEY, on_usage=record)


async def _chunks(backend: GeminiBackend, body: dict[str, JsonValue] = BODY) -> list[StreamChunk]:
    return [chunk async for chunk in backend.stream(body)]


async def test_a_request_is_translated_into_gemini_form_with_the_key_in_a_header() -> None:
    gemini = _Gemini(_answer([{"text": "Done."}]))

    await _chunks(_backend(gemini))

    (request,) = gemini.requests
    assert request.url.path == "/v1beta/models/gemini-3.5-flash:generateContent"
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url)
    sent = json.loads(request.content)
    assert sent["systemInstruction"] == {"parts": [{"text": "You are Orvane."}]}
    assert [c["role"] for c in sent["contents"]] == ["user", "model", "user"]
    assert sent["contents"][1]["parts"] == [
        {"functionCall": {"name": "web_read", "args": {"url": "https://a.example"}}}
    ]
    assert sent["contents"][2]["parts"] == [
        {"functionResponse": {"name": "web_read", "response": {"content": "$h1 is ready"}}}
    ]
    (declaration,) = sent["tools"][0]["functionDeclarations"]
    assert declaration["name"] == "files.create_folder"
    assert "additionalProperties" not in json.dumps(declaration)
    assert sent["generationConfig"] == {"temperature": 0.3, "maxOutputTokens": 256}


async def test_text_answers_come_back_as_one_finished_chunk() -> None:
    usage: list[Usage] = []
    (chunk,) = await _chunks(_backend(_Gemini(_answer([{"text": "Hel"}, {"text": "lo."}])), usage))

    assert chunk.content == "Hello."
    assert chunk.stop_reason is StopReason.STOP
    assert usage == [Usage(input_tokens=120, output_tokens=30)]


async def test_function_calls_come_back_as_tool_calls() -> None:
    answer = _answer([{"functionCall": {"name": "files.create_folder", "args": {"path": "Work"}}}])

    (chunk,) = await _chunks(_backend(_Gemini(answer)))

    assert chunk.tool_calls == (ToolCall(name="files.create_folder", arguments={"path": "Work"}),)


async def test_a_cut_off_answer_says_so() -> None:
    (chunk,) = await _chunks(_backend(_Gemini(_answer([{"text": "Half"}], finish="MAX_TOKENS"))))

    assert chunk.stop_reason is StopReason.LENGTH


@pytest.mark.parametrize(
    "answer",
    [
        _answer([], finish="SAFETY"),
        {"candidates": []},
        {"promptFeedback": {"blockReason": "SAFETY"}},
        _answer([{"inlineData": {"mimeType": "image/png", "data": "AA=="}}]),
    ],
)
async def test_a_blocked_or_empty_answer_is_a_model_error(answer: dict[str, JsonValue]) -> None:
    with pytest.raises(ModelProtocolError):
        await _chunks(_backend(_Gemini(answer)))


@pytest.mark.parametrize("status", [400, 403, 429, 500])
async def test_a_refused_call_is_unavailable_and_never_quotes_the_key(status: int) -> None:
    with pytest.raises(ModelUnavailableError) as caught:
        await _chunks(_backend(_Gemini({"error": {"message": f"bad key {KEY}"}}, status=status)))

    assert KEY not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert caught.value.http_status == status


async def test_structured_output_is_not_sent_to_the_cloud() -> None:
    with pytest.raises(ModelProtocolError):
        await _chunks(
            _backend(_Gemini(_answer([{"text": "{}"}]))), {**BODY, "format": {"type": "object"}}
        )


def _declarations_of(tools: list[JsonValue]) -> list[dict[str, JsonValue]]:
    declared = _request({"messages": [], "tools": tools})["tools"]
    assert isinstance(declared, list)
    (group,) = declared
    assert isinstance(group, dict)
    functions = group["functionDeclarations"]
    assert isinstance(functions, list)
    return [function for function in functions if isinstance(function, dict)]


def _schema_keywords(schema: JsonValue) -> set[str]:
    """Every schema keyword used, at every level, skipping the names of properties."""
    if not isinstance(schema, dict):
        return set()
    found = set(schema)
    for key, value in schema.items():
        if key == "properties" and isinstance(value, dict):
            for nested in value.values():
                found |= _schema_keywords(nested)
        elif isinstance(value, dict):
            found |= _schema_keywords(value)
    return found


def test_a_property_named_like_a_schema_keyword_is_kept() -> None:
    # A note's "title" is an argument, not the JSON-schema keyword "title": dropping it left
    # `required` naming a missing property, and Gemini refused every request (HTTP 400).
    (declaration,) = _declarations_of(
        [
            {
                "type": "function",
                "function": {
                    "name": "notes.create",
                    "description": "Create a note.",
                    "parameters": {
                        "type": "object",
                        "title": "NoteArgs",
                        "properties": {
                            "title": {"type": "string", "title": "Title"},
                            "body": {"type": "string"},
                        },
                        "required": ["title", "body"],
                        "additionalProperties": False,
                    },
                },
            }
        ]
    )

    assert declaration["parameters"] == {
        "type": "object",
        "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
        "required": ["title", "body"],
    }


def test_every_tool_the_planner_offers_translates_into_a_valid_declaration() -> None:
    specs = [
        *(
            ToolSpec(name=tool_id, description=tool_id, parameters=parameters_for(tool_id))
            for tool_id in sorted(PUBLIC_TOOLS)
        ),
        WEB_READ_SPEC,
        WEB_SEARCH_SPEC,
    ]
    tools: list[JsonValue] = [
        {
            "type": "function",
            "function": {
                "name": spec.name,
                "description": spec.description,
                "parameters": json.loads(json.dumps(dict(spec.parameters))),
            },
        }
        for spec in specs
    ]

    for declaration in _declarations_of(tools):
        parameters = declaration["parameters"]
        assert isinstance(parameters, dict), declaration["name"]
        properties = parameters.get("properties", {})
        assert isinstance(properties, dict)
        required = parameters.get("required", [])
        assert isinstance(required, list)
        assert set(map(str, required)) <= set(properties), declaration["name"]
        assert not _schema_keywords(parameters) & {"additionalProperties", "$schema", "title"}
