"""What Orvane says to a model and what it answers, as closed types (ADR 0006).

The runtime accepts any role and generates until stopped, so the shape of a conversation is fixed
here: four roles, tool calls only from the assistant, tool results only with the tool's name, and
a bound on every answer. JSON numbers must be finite and text valid Unicode, because every call is
recorded as canonical JSON and the Ledger refuses anything else.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Final, NoReturn, final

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
from orvane.kernel.events import TaintLabel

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


_UNTRUSTED_SOURCE: Final = re.compile(r"[a-z0-9_.-]{1,32}")


@final
class UntrustedText:
    """Content from outside the trust boundary: web pages, email, files, screen text, chats.

    It is deliberately not text: it has no `str` attribute, its `repr` shows only its source and
    length, and no message, tool or request field accepts it, so untrusted content cannot be put
    into a conversation that can call tools (invariant 2) by accident. The one way to read it,
    `text_for_quarantine`, is called only by `ModelClient.extract`, which a structural test
    enforces. The taint of a call therefore follows from what it reads, not from what its caller
    declares. Errors never quote the content.
    """

    __slots__ = ("_untrusted_source", "_untrusted_text")
    _untrusted_source: str
    _untrusted_text: str

    def __init__(self, *, source: str, text: str) -> None:
        """Wrap `text` from `source`.

        Args:
            source: Where the text came from, such as `web` or `gmail`: 1 to 32 characters of
                lowercase letters, digits, `_`, `.` and `-`. It becomes `untrusted:<source>`.
            text: The content.

        Raises:
            ValueError: If `source` is malformed, or `text` is not a string of valid Unicode of
                at most `MAX_MESSAGE_CHARS` characters.
        """
        if not isinstance(source, str) or _UNTRUSTED_SOURCE.fullmatch(source) is None:
            raise ValueError("an untrusted source is a short lowercase name")
        if not isinstance(text, str) or len(text) > MAX_MESSAGE_CHARS:
            raise ValueError(
                f"untrusted text is a string of at most {MAX_MESSAGE_CHARS} characters"
            )
        if _SURROGATE.search(text) is not None:
            raise ValueError("untrusted text must be valid Unicode")
        object.__setattr__(self, "_untrusted_source", source)
        object.__setattr__(self, "_untrusted_text", text)

    @property
    def source(self) -> str:
        """Where the text came from."""
        return self._untrusted_source

    @property
    def taint(self) -> TaintLabel:
        """The Ledger taint label of this content."""
        return f"untrusted:{self._untrusted_source}"

    def text_for_quarantine(self) -> str:
        """Return the content, for the quarantine tier's prompt only."""
        return self._untrusted_text

    def __eq__(self, other: object) -> bool:
        """Equal if from the same source with the same text."""
        if not isinstance(other, UntrustedText):
            return NotImplemented
        return (self._untrusted_source, self._untrusted_text) == (
            other._untrusted_source,
            other._untrusted_text,
        )

    def __hash__(self) -> int:
        """Hash consistently with `__eq__`."""
        return hash((self._untrusted_source, self._untrusted_text))

    def __setattr__(self, name: str, value: object) -> None:
        """Refuse changes: content is fixed, and validated, when it is wrapped."""
        raise AttributeError("untrusted text cannot be changed")

    def __delattr__(self, name: str) -> None:
        """Refuse changes: content is fixed when it is wrapped."""
        raise AttributeError("untrusted text cannot be changed")

    def __reduce__(self) -> NoReturn:
        """Refuse serialisation, which would expose the content."""
        raise TypeError("untrusted text cannot be serialised")

    def __repr__(self) -> str:
        """Show the source and length, never the text."""
        return (
            f"UntrustedText(source={self._untrusted_source!r}, chars={len(self._untrusted_text)})"
        )


@dataclass(frozen=True, slots=True)
class ExtractionRequest:
    """Untrusted content for the quarantine tier to turn into a typed value.

    It has no way to offer tools. The instructions go in the system message and each untrusted
    part in a separate user message, so parts never run together. Errors never quote content.

    Attributes:
        instructions: What to extract. They are Orvane's own: never build them from content.
        content: The untrusted parts to read, at least one and at most `MAX_UNTRUSTED_PARTS`.
        max_tokens: Most tokens the answer may have.
        closing: Orvane's own words after the content, such as the user's question, or None.
            Sent as a final system message, so instructions that never change stay a prefix
            the model runtime can cache. Never build it from content.
    """

    instructions: str
    content: tuple[UntrustedText, ...]
    max_tokens: int
    closing: str | None = None

    def __post_init__(self) -> None:
        """Refuse malformed requests before anything is sent.

        Raises:
            ValueError: If the instructions are empty, too long or not valid Unicode, the content
                is not a tuple of 1 to `MAX_UNTRUSTED_PARTS` `UntrustedText`s, or `max_tokens` is
                not an integer from 1 to `MAX_TOKENS_LIMIT`.
        """
        if (
            not isinstance(self.instructions, str)
            or not 0 < len(self.instructions) <= MAX_MESSAGE_CHARS
        ):
            raise ValueError(f"instructions are 1 to {MAX_MESSAGE_CHARS} characters")
        if _SURROGATE.search(self.instructions) is not None:
            raise ValueError("instructions must be valid Unicode")
        if self.closing is not None and (
            not isinstance(self.closing, str)
            or not 0 < len(self.closing) <= MAX_MESSAGE_CHARS
            or _SURROGATE.search(self.closing) is not None
        ):
            raise ValueError(f"a closing is 1 to {MAX_MESSAGE_CHARS} characters of valid Unicode")
        if (
            not isinstance(self.content, tuple)
            or not 0 < len(self.content) <= MAX_UNTRUSTED_PARTS
            or not all(isinstance(part, UntrustedText) for part in self.content)
        ):
            raise ValueError(
                f"content is a tuple of 1 to {MAX_UNTRUSTED_PARTS} UntrustedText parts"
            )
        if (
            not isinstance(self.max_tokens, int)
            or isinstance(self.max_tokens, bool)
            or not 0 < self.max_tokens <= MAX_TOKENS_LIMIT
        ):
            raise ValueError(f"max_tokens is an integer from 1 to {MAX_TOKENS_LIMIT}")

    @property
    def taint(self) -> frozenset[TaintLabel]:
        """The taint labels of every source read."""
        return frozenset(part.taint for part in self.content)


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
