"""Errors raised when a tool, manifest or execution step fails."""

from orvane.common.errors import OrvaneError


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
