"""Errors raised when a tool, manifest or execution step fails."""

from __future__ import annotations

from typing import TYPE_CHECKING

from orvane.common.errors import OrvaneError

if TYPE_CHECKING:
    from orvane.action.types import Rollback


class ActionError(OrvaneError):
    """Base class for the action plane."""


class ManifestError(ActionError):
    """A tool manifest is invalid or inconsistent."""


class UnknownToolError(ActionError):
    """No tool is registered under this id."""


class ExecutionError(ActionError):
    """The tool ran but failed, or the environment blocked it."""


class VerificationError(ActionError):
    """The postcondition did not hold after the tool ran."""


class UndoError(ActionError):
    """There is nothing to undo, or the compensating action could not be applied."""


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
