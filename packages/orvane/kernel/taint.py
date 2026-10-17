"""Where a value came from, and what kind of place it may go (U7, blueprint 34.6).

These are the shared vocabulary of the flow policy: the action plane declares a `Sink` for every
tool argument, and the glassbox records which `Source` each untrusted value came from. How a
source taints a value and what each sink accepts is the flow policy's decision, not these types'.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class Source(StrEnum):
    """Where a value came from."""

    USER_UTTERANCE = "user_utterance"
    CHANNEL_OWNER_TYPED = "channel_owner_typed"
    WEB = "web"
    EMAIL_BODY = "email_body"
    SCREEN_OCR = "screen_ocr"
    SCREEN_A11Y = "screen_a11y"
    FILE_CONTENTS = "file_contents"
    CHANNEL_FORWARDED = "channel_forwarded"
    MCP_CLIENT_REQUEST = "mcp_client_request"


SOURCE_WORDS: Final = {
    Source.USER_UTTERANCE: "you",
    Source.CHANNEL_OWNER_TYPED: "your own message",
    Source.WEB: "a web page",
    Source.EMAIL_BODY: "an email",
    Source.SCREEN_OCR: "text on the screen",
    Source.SCREEN_A11Y: "text on the screen",
    Source.FILE_CONTENTS: "a file",
    Source.CHANNEL_FORWARDED: "a forwarded message",
    Source.MCP_CLIENT_REQUEST: "another program's request",
}
"""How each source is named to the user: fixed words, never text from the source."""


class Taint(StrEnum):
    """How far a value is trusted, from most to least."""

    TRUSTED = "trusted"
    UNTRUSTED = "untrusted"
    UNTRUSTED_INSTRUCTION = "untrusted_instruction"
    """Untrusted, and phrased as a request to act (an MCP client's call)."""


class Sink(StrEnum):
    """What kind of place a value goes."""

    DISPLAY = "display"
    SPEECH = "speech"
    TEXT = "text"
    """Content Orvane writes, such as a note."""
    SETTING = "setting"
    """A number or switch, such as a volume level."""
    APP = "app"
    KEYSTROKES = "keystrokes"
    """Text typed into another application."""
    URL = "url"
    RECIPIENT = "recipient"
    PATH = "path"
    SHELL = "shell"
    PAYMENT = "payment"


ARGUMENT_SINKS: Final = frozenset(Sink) - {Sink.DISPLAY, Sink.SPEECH}
"""What a tool argument may be declared as; showing and saying are not arguments."""


@dataclass(frozen=True, slots=True)
class Provenance:
    """An untrusted tool argument: which one, where its value came from, and whether to ask.

    Attributes:
        argument: The argument's name.
        sources: Where its value came from.
        confirm: Whether the flow policy requires the user's approval before it runs.
    """

    argument: str
    sources: frozenset[Source]
    confirm: bool = False
