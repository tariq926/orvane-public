"""Invocations, results and undo records for the action plane."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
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


@dataclass(frozen=True, slots=True)
class Verified:
    """The tool ran and its postcondition held."""

    outcome: ToolOutcome


@dataclass(frozen=True, slots=True)
class Unverified:
    """The tool ran but its postcondition did not hold, so it must not be reported as done.

    Attributes:
        outcome: What the tool returned, including its undo, needed to roll it back.
        check: The failed postcondition, in Orvane's own words (never user content).
    """

    outcome: ToolOutcome
    check: str


RunReport = Verified | Unverified
"""What running one tool established: never a bare outcome, so failure cannot be ignored."""


class Rollback(StrEnum):
    """What happened to an action whose postcondition did not hold."""

    ROLLED_BACK = "rolled_back"
    """Its undo ran and was itself verified."""
    AWAITING_UNDO = "awaiting_undo"
    """Its undo needs confirmation, so it stays on the undo stack for the user."""
    FAILED = "failed"
    """Its undo failed or could not be confirmed either."""
    NOT_POSSIBLE = "not_possible"
    """It has no undo, it was itself an undo, or the mode does not allow its undo."""


UNDO_TOOL: Final = "__undo__"
"""Invocation name that asks the gateway to undo an action instead of running a tool."""
