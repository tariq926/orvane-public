"""Errors raised when a tool, manifest or execution step fails."""

from __future__ import annotations

from typing import TYPE_CHECKING

from orvane.common.errors import OrvaneError

if TYPE_CHECKING:
    from orvane.action.types import Rollback
    from orvane.kernel.risk import Reversibility


class ActionError(OrvaneError):
    """Base class for the action plane."""


class ManifestError(ActionError):
    """A tool manifest is invalid or inconsistent."""


class UnknownToolError(ActionError):
    """No tool is registered under this id."""


class ExecutionError(ActionError):
    """The tool ran but failed, or the environment blocked it."""


class InvalidArgumentsError(ExecutionError):
    """The arguments could never run: malformed, or reaching outside what the tool may touch.

    Raised by admission, before policy, spending or any approval card, so a user is never asked
    to approve what would be refused anyway.
    """


class ProtectedPathError(ExecutionError):
    """The path is Orvane's own data or settings, or a holding folder: it is never deleted."""


class CannotHoldError(ExecutionError):
    """The path could not be held for undo (a read-only disk, say), so it was not deleted."""


class RefusalError(ExecutionError):
    """A refusal whose type tells the user why.

    Admission keeps it as it is, rather than reporting the arguments as malformed.
    """


class NotOpenedByOrvaneError(RefusalError):
    """Orvane did not open that app, so it will not close it: only apps it started are closed."""


class CloseUnavailableError(ExecutionError):
    """The desktop cannot close the app the way its close button does, so nothing was closed."""


class VerificationError(ActionError):
    """The postcondition did not hold after the tool ran."""


class UndoError(ActionError):
    """An undo was asked for that cannot be carried out."""


class NothingToUndoError(UndoError):
    """No action is waiting to be undone, or none with the requested id."""


class NotUndoableError(UndoError):
    """The most recent action has no undo, so nothing is reversed in its place.

    Attributes:
        tool: The action that cannot be undone.
        reversibility: Its declared class, which says whether it ever could be.
    """

    def __init__(self, tool: str, reversibility: Reversibility) -> None:
        """Record which action cannot be undone."""
        super().__init__("the most recent action cannot be undone")
        self.tool = tool
        self.reversibility = reversibility


class ActionNotVerifiedError(ActionError):
    """A tool ran but its postcondition did not hold, so it is not done.

    Attributes:
        tool: The tool that was not confirmed.
        rollback: What was done about it.
    """

    def __init__(self, tool: str, rollback: Rollback) -> None:
        """Record which tool was not confirmed and what happened to its effect."""
        super().__init__("the action could not be confirmed")
        self.tool = tool
        self.rollback = rollback
