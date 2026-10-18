"""Failures of model access. Messages name the tier and the failure, never prompt or answer text."""

from __future__ import annotations

from typing import Self

from orvane.common.errors import OrvaneError


class ModelError(OrvaneError):
    """Base class for model access failures. Every subclass takes exactly one message."""

    def __init__(self, message: str) -> None:
        """Hold `message`, which must not contain prompt or answer text."""
        super().__init__(message)

    def in_tier(self, tier: str) -> Self:
        """Return a fresh error of the same kind whose message names `tier`.

        The copy has no traceback, cause or context, so raising it outside an `except` block
        drops everything the original was chained to.
        """
        return type(self)(f"{tier} tier: {self}")


class ModelConfigError(ModelError):
    """The model configuration is unreadable or invalid."""


class TierDisabledError(ModelError):
    """The requested tier has no model configured."""


class ModelUnavailableError(ModelError):
    """The model runtime cannot be reached, or the connection failed mid-response."""

    http_status: int | None

    def __init__(self, message: str, *, http_status: int | None = None) -> None:
        """Hold `message`; `http_status` is set when an HTTP peer refused the call."""
        super().__init__(message)
        self.http_status = http_status


class ModelTimeoutError(ModelError):
    """The model runtime did not answer in time."""


class ModelRuntimeUntrustedError(ModelError):
    """The model runtime's port is held by an untrusted user, or its owner cannot be verified."""


class ModelNotInstalledError(ModelError):
    """The model runtime does not have the tier's model."""


class ModelProtocolError(ModelError):
    """The model runtime answered outside its protocol, or beyond Orvane's size limits."""


class ModelOutputError(ModelError):
    """A quarantine answer does not match the requested output model."""
