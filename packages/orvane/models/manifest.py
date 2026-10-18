"""The model manifest: every model file Orvane may load, pinned by size and SHA-256 (ADR 0011).

A model is usable only if the manifest lists it. Each file declares a format, and only formats
that cannot execute code when loaded are representable: ONNX, GGUF and safetensors weights, plus
plain-text tokenizer and configuration files. Pickle-based checkpoints have no format value, so
they cannot be listed at all.
"""

from __future__ import annotations

import json
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Annotated, Final, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from orvane.common.documents import DocumentError, read_document
from orvane.models.errors import ManifestError, UnknownModelError

MANIFEST_VERSION: Final = 1
MANIFEST_FILENAME: Final = "model-manifest.yaml"
"""The manifest's name inside the configuration directory."""
DEFAULT_MANIFEST_PATH: Final = Path("config") / MANIFEST_FILENAME
MAX_MODEL_FILE_BYTES: Final = 64 << 30
"""Largest file a pin may declare (64 GiB): bounds downloads and catches typos."""
MAX_TEXT_FILE_BYTES: Final = 16 << 20
"""Largest tokenizer or configuration file (16 MiB); these are read whole to check them."""

_STRICT = ConfigDict(frozen=True, extra="forbid", strict=True)
_PATH_PART = r"[A-Za-z0-9_][A-Za-z0-9._-]*"


class FileFormat(StrEnum):
    """Formats a model file may have; none of them can run code when loaded."""

    ONNX = "onnx"
    GGUF = "gguf"
    SAFETENSORS = "safetensors"
    TEXT = "text"
    """UTF-8 tokenizer, vocabulary or configuration data (`.txt` or `.json`)."""
    DATA = "data"
    """Raw tables a runtime reads with its own parser (a voice table, phoneme data): `.bin` or
    no suffix. Never unpickled, unpacked or executed; pickle, archive and executable content is
    refused (ADR 0031)."""


SUFFIXES: Final[dict[FileFormat, frozenset[str]]] = {
    FileFormat.ONNX: frozenset({".onnx"}),
    FileFormat.GGUF: frozenset({".gguf"}),
    FileFormat.SAFETENSORS: frozenset({".safetensors"}),
    FileFormat.TEXT: frozenset({".txt", ".json"}),
    FileFormat.DATA: frozenset({".bin", ""}),
}
"""The file name suffixes each format must use, so a file's name never contradicts its pin."""


class ModelFile(BaseModel):
    """One pinned file of a model."""

    model_config = _STRICT

    path: str = Field(min_length=1, max_length=255, pattern=rf"^{_PATH_PART}(/{_PATH_PART})*$")
    """Where the file lives inside the model's directory; relative, no `..`, no hidden parts."""
    url: str = Field(min_length=1, max_length=2048)
    """Where to download it; HTTPS only, ideally pinned to an immutable revision."""
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=1, le=MAX_MODEL_FILE_BYTES)
    format: FileFormat

    @field_validator("url")
    @classmethod
    def _https_only(cls, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("must be an https URL with a host")
        if parts.username is not None or parts.password is not None:
            raise ValueError("must not carry credentials")
        if parts.fragment:
            raise ValueError("must not have a fragment")
        return url

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if PurePosixPath(self.path).suffix not in SUFFIXES[self.format]:
            raise ValueError(f"a {self.format.value} file must end in one of the format's suffixes")
        if self.format is FileFormat.TEXT and self.size > MAX_TEXT_FILE_BYTES:
            raise ValueError("a text file must not exceed 16 MiB")
        return self


class ModelEntry(BaseModel):
    """One model: an identifier, its licence and its pinned files."""

    model_config = _STRICT

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]{0,63}$")
    """Also the model's directory name in the store."""
    license: str = Field(pattern=r"^[A-Za-z0-9.+-]{1,64}$")
    """SPDX identifier of the weights' licence, which can differ from the runtime's."""
    files: Annotated[tuple[ModelFile, ...], Field(min_length=1, max_length=64)]
    optional: bool = False
    """Left out of a bare `orvane models download`; fetched only when named (large upgrades)."""

    @model_validator(mode="after")
    def _unique_paths(self) -> Self:
        paths = [file.path for file in self.files]
        if len(set(paths)) != len(paths):
            raise ValueError("file paths must be unique")
        return self

    def file(self, path: str) -> ModelFile:
        """Return the pin for `path`.

        Raises:
            UnknownModelError: The model has no file at `path`.
        """
        for pinned in self.files:
            if pinned.path == path:
                return pinned
        raise UnknownModelError(f"model {self.id} has no file {path}")


class ModelManifest(BaseModel):
    """Every model Orvane may load."""

    model_config = _STRICT

    version: int = Field(ge=MANIFEST_VERSION, le=MANIFEST_VERSION)
    models: tuple[ModelEntry, ...]

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        ids = [model.id for model in self.models]
        if len(set(ids)) != len(ids):
            raise ValueError("model ids must be unique")
        return self

    def entry(self, model_id: str) -> ModelEntry:
        """Return the model `model_id`.

        Raises:
            UnknownModelError: The manifest does not list it.
        """
        for model in self.models:
            if model.id == model_id:
                return model
        raise UnknownModelError(f"the manifest does not list model {model_id}")


def load_manifest(path: Path = DEFAULT_MANIFEST_PATH) -> ModelManifest:
    """Strictly load the manifest at `path`.

    Blocking file I/O: async callers should run it in a worker thread.

    Raises:
        ManifestError: The file is unreadable, ambiguous or invalid. Validation problems are
            reported by location and rule, never by value.
    """
    try:
        document = read_document(path)
    except DocumentError as err:
        unreadable = str(err)
    else:
        return _validate(path, json.dumps(document))
    raise ManifestError(unreadable)


def _validate(path: Path, document: str) -> ModelManifest:
    try:
        return ModelManifest.model_validate_json(document)
    except ValidationError as err:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or '(root)'}: {error['msg']}"
            for error in err.errors(include_url=False, include_input=False)
        )
    raise ManifestError(f"{path.name}: {problems}")
