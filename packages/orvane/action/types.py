"""Invocations, results and undo records for the action plane."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from pydantic import JsonValue

from orvane.action.manifest import ToolManifest
from orvane.kernel.taint import Provenance

Args = dict[str, JsonValue]
"""Tool arguments as plain JSON values."""


@dataclass(frozen=True, slots=True)
class ToolInvocation:
    """One call to a registered tool."""

    tool: str
    args: Args
    confirmed: bool = False
    """Whether the user already approved a tier that needs confirmation."""
    provenance: tuple[Provenance, ...] = ()
    """The arguments whose values came from outside the trust boundary (U7, ADR 0029)."""


@dataclass(frozen=True, slots=True)
class ToolEffect:
    """What a tool handler did, as it reports it; the runner then verifies it.

    Attributes:
        result: What the tool returns, checked by its postcondition.
        undo: The invocation that reverses it; for a delayable tool, the cancel.
        commit: For a delayable (R2) tool only, the invocation that finishes it when its
            Outbox countdown ends (ADR 0020).
    """

    result: dict[str, object]
    undo: ToolInvocation | None = None
    commit: ToolInvocation | None = None


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """What happened when a tool ran."""

    manifest: ToolManifest
    args: Args
    result: JsonValue
    undo: ToolInvocation | None
    """The invocation that reverses it, if any; for a delayable action, its cancel."""
    commit: ToolInvocation | None = None
    """For a delayable action, the invocation that finishes it after its countdown."""
    method: str | None = None
    """The second method it ran on (U4 ladder), or None for the tool's first method."""


class RunRole(StrEnum):
    """Why a tool ran, as the Ledger records it."""

    ACTION = "action"
    """Asked for by a principal."""
    UNDO = "undo"
    """Reversing an earlier action: "undo that", a rollback, or cancelling a held action."""
    COMMIT = "commit"
    """Finishing a held action whose Outbox countdown ended."""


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
