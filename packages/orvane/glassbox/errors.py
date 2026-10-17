"""Errors from policy and capability checks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from orvane.common.errors import OrvaneError
from orvane.kernel.taint import Sink, Source

if TYPE_CHECKING:
    from orvane.glassbox.approvals import ApprovalCard


class GlassBoxError(OrvaneError):
    """Base class for the trust layer."""


class PolicyDeniedError(GlassBoxError):
    """The policy engine refused the action."""


class ConfirmationRequiredError(GlassBoxError):
    """The action needs explicit confirmation before it can run.

    Attributes:
        card: The preview card and approval to grant, when the gateway opened one; None when
            the policy engine is asked directly.
    """

    def __init__(self, message: str, *, card: ApprovalCard | None = None) -> None:
        """Say why confirmation is needed and, if one was opened, which approval grants it."""
        super().__init__(message)
        self.card = card


class TokenError(GlassBoxError):
    """A capability token is missing, expired or does not match."""


class TokenMismatchError(TokenError):
    """The token does not authorize this invocation."""


class TokenExpiredError(TokenError):
    """The token has expired or been used up."""


class StoppedError(GlassBoxError):
    """A stop came after this request began, so the action it asked for will not run."""


class SafeModeError(GlassBoxError):
    """Safe mode is on: nothing but undo runs until a typed resume."""


class SafetyError(GlassBoxError):
    """A safety control was used from a source that may not use it."""


class ApprovalError(GlassBoxError):
    """An approval could not be granted."""


class NoSuchApprovalError(ApprovalError):
    """No open approval has this id for this approver: never opened, used, closed or voided."""


class ApprovalExpiredError(ApprovalError):
    """The approval was not granted in time; the action has to be asked for again."""


class TypedApprovalRequiredError(ApprovalError):
    """Approvals are given by typing; a spoken yes never grants one (Phase 2 rule, ADR 0022)."""


class SecondFactorRequiredError(ApprovalError):
    """This approval needs the code shown on the Orvane screen, typed; voice never suffices."""


class SystemAuthenticationFailedError(ApprovalError):
    """The system password was not given: refused, dismissed, or no dialog could be shown.

    Attributes:
        attempts_left: How many more tries remain; at 0 the approval is closed.
    """

    def __init__(self, attempts_left: int) -> None:
        """Record how many attempts remain."""
        super().__init__("the system password was not confirmed")
        self.attempts_left = attempts_left


class WrongCodeError(ApprovalError):
    """The code did not match. After the last attempt the approval is closed.

    Attributes:
        attempts_left: How many more codes may be tried.
    """

    def __init__(self, attempts_left: int) -> None:
        """Record how many attempts remain; the message never quotes either code."""
        super().__init__("that code does not match")
        self.attempts_left = attempts_left


class NothingToExplainError(GlassBoxError):
    """No action has this id, or none has been done, so there is nothing to explain."""


class SpendingError(GlassBoxError):
    """A spend cannot be checked against the budget: an unreadable amount or another currency."""


class SpendingCapError(SpendingError):
    """A spend would go over a cap; it is refused whatever the tier, mode or approval.

    Attributes:
        period: Which cap: "day" or "month".
    """

    def __init__(self, period: str) -> None:
        """Name the cap that would be exceeded."""
        super().__init__(f"that would go over the {period}ly spending cap")
        self.period = period


class SelfAuditFailedError(GlassBoxError):
    """The security self-audit found a failure, so the daemon will not serve (ADR 0024)."""


class HandleError(GlassBoxError):
    """A handle could not be used: the store is full, or a reference is not a whole handle."""


class UnknownHandleError(HandleError):
    """No handle by that name was given in this request; the name is never echoed."""


class HandleInterpolationError(HandleError):
    """A handle was mixed into a longer value or nested; a value is trusted or one handle."""


class FlowDeniedError(GlassBoxError):
    """The flow policy refused an untrusted value for a tool argument (U7, ADR 0029).

    It names the tool, argument, sink and sources, never the value.

    Attributes:
        tool: The tool asked for.
        argument: The argument the value was for.
        sink: That argument's declared sink, or None if it declares none.
        sources: Where the value came from.
    """

    def __init__(
        self, tool: str, argument: str, sink: Sink | None, sources: frozenset[Source]
    ) -> None:
        """Record what was refused."""
        super().__init__("an untrusted value may not go there")
        self.tool = tool
        self.argument = argument
        self.sink = sink
        self.sources = sources


class FlowPolicyError(GlassBoxError):
    """The flow policy document is invalid or would loosen what may never be loosened."""
