"""Errors of the model supply chain (U20, ADR 0011).

Messages name the model and file but never quote file contents, URLs with credentials, or
full filesystem paths.
"""

from __future__ import annotations

from orvane.common.errors import OrvaneError


class ModelSupplyError(OrvaneError):
    """A model cannot be used: unlisted, missing, altered, unsafe or of a forbidden format."""


class ManifestError(ModelSupplyError):
    """The model manifest is unreadable or invalid."""


class UnknownModelError(ModelSupplyError):
    """The manifest does not list the requested model."""


class ModelMissingError(ModelSupplyError):
    """A model file has not been downloaded."""


class ModelIntegrityError(ModelSupplyError):
    """A model file's size or SHA-256 differs from its pin."""


class ModelFormatError(ModelSupplyError):
    """A model file is not the non-executable format its pin declares."""


class UnsafeModelStoreError(ModelSupplyError):
    """The model directory or a file in it is not private to the user, or is a symlink."""


class ModelDownloadError(ModelSupplyError):
    """A model file could not be fetched over HTTPS."""
