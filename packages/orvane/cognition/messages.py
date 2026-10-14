"""What Orvane says to a model and what it answers, as closed types (ADR 0006).

The runtime accepts any role and generates until stopped, so the shape of a conversation is fixed
here: four roles, tool calls only from the assistant, tool results only with the tool's name, and
a bound on every answer. JSON numbers must be finite and text valid Unicode, because every call is
recorded as canonical JSON and the Ledger refuses anything else.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated, Final

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    model_validator,
)

from orvane.kernel.canonical import canonical_json

_STRICT: Final = ConfigDict(frozen=True, extra="forbid", strict=True)

MAX_MESSAGE_CHARS: Final = 1 << 20
"""Longest single message; the largest context windows are far smaller than this."""

MAX_TOKENS_LIMIT: Final = 32_768
"""Largest `max_tokens` a request may ask for."""

MAX_UNTRUSTED_PARTS: Final = 16
"""Most untrusted parts one extraction may read."""

MAX_JSON_DEPTH: Final = 32
"""Deepest nesting of tool arguments and parameters; deeper values exhaust recursive encoders."""

ToolName = Annotated[
    str,
    StringConstraints(max_length=64, pattern=r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$"),
]
"""A tool's dotted lowercase name, such as `files.move`."""


_SURROGATE: Final = re.compile(r"[\ud800-\udfff]")


def _refuse_surrogates(value: object) -> object:
    """Refuse lone surrogates before `str` validation, which would pass them through."""
    if isinstance(value, str) and _SURROGATE.search(value):
        raise ValueError("text must be valid Unicode")
    return value


def _nesting_depth(value: JsonValue) -> int:
    """Return how deeply `value` nests arrays and objects, without recursion."""
    deepest = 0
    pending: list[tuple[JsonValue, int]] = [(value, 1)]
    while pending:
        node, depth = pending.pop()
        if isinstance(node, dict):
            children: list[JsonValue] = list(node.values())
        elif isinstance(node, list):
            children = node
        else:
            continue
        deepest = max(deepest, depth)
        pending.extend((child, depth + 1) for child in children)
    return deepest


def _canonical_object(value: dict[str, JsonValue]) -> dict[str, JsonValue]:
    if _nesting_depth(value) > MAX_JSON_DEPTH:
        raise ValueError(f"JSON nests deeper than {MAX_JSON_DEPTH} levels")
    try:
        canonical_json(value)
    except ValueError:
        malformed = True
    else:
        malformed = False
    if malformed:
        raise ValueError("JSON numbers must be finite and text valid Unicode")
    return value


Text = Annotated[str, BeforeValidator(_refuse_surrogates)]
"""Text that can be encoded as UTF-8, and so recorded: no lone surrogates."""

JsonObject = Annotated[dict[str, JsonValue], AfterValidator(_canonical_object)]
"""A JSON object canonical JSON can encode: finite numbers, valid text, at most 32 levels deep."""


class Role(StrEnum):
    """Who a message is from."""

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class ToolCall(BaseModel):
    """A tool the model asks to run. A request only: the planner and policy decide (invariant 1).

    Attributes:
        name: The tool.
        arguments: Its arguments, as the model produced them.
    """

    model_config = _STRICT

    name: ToolName
    arguments: JsonObject


class ChatMessage(BaseModel):
    """One turn of a conversation.

    Attributes:
        role: Who the message is from.
        content: Its text.
        tool_calls: Tools the assistant asked for; only on assistant messages.
        tool_name: The tool whose result this is; required on tool messages, absent otherwise.
    """

    model_config = _STRICT

    role: Role
    content: Text = Field(max_length=MAX_MESSAGE_CHARS)
    tool_calls: tuple[ToolCall, ...] = ()
    tool_name: ToolName | None = None

    @model_validator(mode="after")
    def _fields_match_role(self) -> ChatMessage:
        if self.tool_calls and self.role is not Role.ASSISTANT:
            raise ValueError("only assistant messages carry tool calls")
        if (self.tool_name is not None) != (self.role is Role.TOOL):
            raise ValueError("tool messages, and only they, name their tool")
        return self


class ToolSpec(BaseModel):
    """A tool offered to the model.

    Attributes:
        name: The tool.
        description: What it does, for the model.
        parameters: JSON schema of its arguments.
    """

    model_config = _STRICT

    name: ToolName
    description: Text = Field(min_length=1, max_length=1024)
    parameters: JsonObject


Messages = Annotated[tuple[ChatMessage, ...], Field(min_length=1)]
MaxTokens = Annotated[int, Field(ge=1, le=MAX_TOKENS_LIMIT)]


class ChatRequest(BaseModel):
    """A conversation for the router, reasoner or deep tier.

    Attributes:
        messages: The conversation so far; at least one message.
        tools: Tools the model may ask for; names must be unique.
        max_tokens: Most tokens the answer may have.
    """

    model_config = _STRICT

    messages: Messages
    tools: tuple[ToolSpec, ...] = ()
    max_tokens: MaxTokens

    @model_validator(mode="after")
    def _tool_names_are_unique(self) -> ChatRequest:
        names = [tool.name for tool in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("tool names must be unique")
        return self


UntrustedSource = Annotated[str, StringConstraints(max_length=32, pattern=r"^[a-z0-9_.-]+$")]
"""Where untrusted content came from, such as `web` or `gmail`; it becomes `untrusted:<source>`."""


class UntrustedText(BaseModel):
    """Content from outside the trust boundary: web pages, email, files, screen text, chats.

    It is its own type, accepted only by `ExtractionRequest`, so no conversation that can call
    tools can hold it (invariant 2) and the taint of a call follows from what it reads rather
    than from what its caller declares.

    Attributes:
        source: Where the text came from.
        text: The text itself.
    """

    model_config = _STRICT

    source: UntrustedSource
    text: Text = Field(max_length=MAX_MESSAGE_CHARS)

    @property
    def taint(self) -> str:
        """The Ledger taint label of this content."""
        return f"untrusted:{self.source}"


class ExtractionRequest(BaseModel):
    """Untrusted content for the quarantine tier to turn into a typed value.

    It has no way to offer tools. The instructions are Orvane's own and go in the system
    message; each untrusted part is a separate user message, so parts never run together.

    Attributes:
        instructions: What to extract; written by Orvane, never derived from the content.
        content: The untrusted parts to read.
        max_tokens: Most tokens the answer may have.
    """

    model_config = _STRICT

    instructions: Text = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    content: Annotated[
        tuple[UntrustedText, ...], Field(min_length=1, max_length=MAX_UNTRUSTED_PARTS)
    ]
    max_tokens: MaxTokens

    @property
    def taint(self) -> frozenset[str]:
        """The taint labels of every source read."""
        return frozenset(part.taint for part in self.content)

    def messages(self) -> tuple[ChatMessage, ...]:
        """The conversation sent to the quarantine tier."""
        instructions = ChatMessage(role=Role.SYSTEM, content=self.instructions)
        parts = (ChatMessage(role=Role.USER, content=part.text) for part in self.content)
        return (instructions, *parts)


class StopReason(StrEnum):
    """Why the model stopped."""

    STOP = "stop"
    """It finished."""
    LENGTH = "length"
    """It reached `max_tokens`; the answer is cut short."""


class ModelResponse(BaseModel):
    """A complete answer.

    Attributes:
        content: The text.
        tool_calls: Tools the model asked for.
        stop_reason: Why it stopped.
    """

    model_config = _STRICT

    content: Text
    tool_calls: tuple[ToolCall, ...] = ()
    stop_reason: StopReason
