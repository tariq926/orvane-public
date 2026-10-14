"""Conversations have a closed shape: four roles, tool fields where they belong, bounded answers."""

import pytest
from pydantic import ValidationError

from orvane.cognition.messages import (
    MAX_TOKENS_LIMIT,
    ChatMessage,
    ChatRequest,
    ExtractionRequest,
    ModelResponse,
    Role,
    StopReason,
    ToolCall,
    ToolSpec,
)

CALL = ToolCall(name="clock.now", arguments={"city": "Nairobi"})
TOOL = ToolSpec(name="clock.now", description="Current time in a city", parameters={})


def user(text: str = "hi") -> ChatMessage:
    return ChatMessage(role=Role.USER, content=text)


def test_roles_are_closed():
    assert {role.value for role in Role} == {"system", "user", "assistant", "tool"}
    with pytest.raises(ValidationError):
        ChatMessage.model_validate_json('{"role": "bogus", "content": "x"}')


def test_assistant_messages_may_carry_tool_calls():
    message = ChatMessage(role=Role.ASSISTANT, content="", tool_calls=(CALL,))
    assert message.tool_calls == (CALL,)


@pytest.mark.parametrize("role", [Role.SYSTEM, Role.USER])
def test_only_assistant_messages_carry_tool_calls(role):
    with pytest.raises(ValidationError, match="only assistant messages carry tool calls"):
        ChatMessage(role=role, content="", tool_calls=(CALL,))


def test_tool_results_name_their_tool():
    assert ChatMessage(role=Role.TOOL, content="14:05", tool_name="clock.now").tool_name


@pytest.mark.parametrize(
    ("role", "tool_name"),
    [(Role.TOOL, None), (Role.USER, "clock.now"), (Role.ASSISTANT, "clock.now")],
)
def test_tool_names_appear_exactly_on_tool_messages(role, tool_name):
    with pytest.raises(ValidationError, match="name their tool"):
        ChatMessage(role=role, content="x", tool_name=tool_name)


@pytest.mark.parametrize("name", ["Files.move", "files..move", "files.", "1files", "a" * 65, ""])
def test_tool_names_are_dotted_lowercase(name):
    with pytest.raises(ValidationError):
        ToolCall(name=name, arguments={})


def test_chat_requests_need_a_message_and_a_bound():
    request = ChatRequest(messages=(user(),), tools=(TOOL,), max_tokens=64)
    assert request.tools == (TOOL,)
    with pytest.raises(ValidationError):
        ChatRequest(messages=(), max_tokens=64)
    with pytest.raises(ValidationError):
        ChatRequest.model_validate({"messages": (user(),)})


@pytest.mark.parametrize("max_tokens", [0, -1, MAX_TOKENS_LIMIT + 1, True])
def test_answer_bounds_must_be_positive_and_limited(max_tokens):
    with pytest.raises(ValidationError):
        ChatRequest(messages=(user(),), max_tokens=max_tokens)


def test_tool_names_in_a_request_are_unique():
    with pytest.raises(ValidationError, match="tool names must be unique"):
        ChatRequest(messages=(user(),), tools=(TOOL, TOOL), max_tokens=8)


def test_extraction_requests_cannot_offer_tools():
    assert "tools" not in ExtractionRequest.model_fields
    with pytest.raises(ValidationError):
        ExtractionRequest.model_validate({"messages": (user(),), "max_tokens": 8, "tools": ()})


def test_responses_round_trip_through_json():
    response = ModelResponse(content="ok", tool_calls=(CALL,), stop_reason=StopReason.STOP)
    dumped = response.model_dump_json()
    assert ModelResponse.model_validate_json(dumped, strict=True) == response
