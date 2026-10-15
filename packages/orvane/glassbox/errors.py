"""Errors from policy and capability checks."""

from orvane.common.errors import OrvaneError


class GlassBoxError(OrvaneError):
    """Base class for the trust layer."""


class PolicyDeniedError(GlassBoxError):
    """The policy engine refused the action."""


class ConfirmationRequiredError(GlassBoxError):
    """The action needs explicit confirmation before it can run."""


class TokenError(GlassBoxError):
    """A capability token is missing, expired or does not match."""


class TokenMismatchError(TokenError):
    """The token does not authorize this invocation."""


class TokenExpiredError(TokenError):
    """The token has expired or been used up."""
