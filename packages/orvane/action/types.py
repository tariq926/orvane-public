"""Invocations, results and undo records for the action plane."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from pydantic import JsonValue

from orvane.action.manifest import ToolManifest

Args = dict[str, JsonValue]
"""Tool arguments as plain JSON values."""


@dataclass(frozen=True, slots=True)
class ToolInvocation:
    """One call to a registered tool."""

    tool: str
    args: Args
    confirmed: bool = False
    """Whether the user already approved a tier that needs confirmation."""


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """What happened when a tool ran."""

    manifest: ToolManifest
    args: Args
    result: JsonValue
    undo: ToolInvocation | None
    """Compensating invocation for R0 actions, if any."""


UNDO_TOOL: Final = "__undo__"
"""Sentinel principal segment for undo-driven executions."""
