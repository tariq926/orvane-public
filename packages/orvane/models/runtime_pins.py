"""Pins for the models the runtime (Ollama) serves, by manifest digest (U20, 4.6).

The model manifest (ADR 0011) pins the files Orvane downloads. The planner's and reader's models
live in Ollama and are named by tag, which an `ollama pull` or a tampered store can re-point at
different weights. `config/runtime-pins.yaml` records the digest Ollama reports for each
configured model (its manifest digest covers every layer); the self-audit compares them at
every start. Ollama's answers are validated: digests must be SHA-256, and licence text is only
matched against known licences, never stored.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Final, Literal, Self

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from orvane.cognition.tiers import DisabledTier, ModelsConfig
from orvane.common.documents import DocumentError, read_document

RUNTIME_PINS_FILENAME: Final = "runtime-pins.yaml"
UNKNOWN_LICENCE: Final = "unknown"
_DIGEST: Final = re.compile(r"[0-9a-f]{64}")
_LICENCES: Final = (
    (re.compile(r"apache license", re.IGNORECASE), "Apache-2.0"),
    (re.compile(r"^\s*mit license", re.IGNORECASE), "MIT"),
    (re.compile(r"llama\s*(\d(?:\.\d)?)\s*community license", re.IGNORECASE), "Llama-{0}"),
    (re.compile(r"gemma terms of use", re.IGNORECASE), "Gemma"),
    (re.compile(r"tongyi qianwen|qwen license", re.IGNORECASE), "Qwen"),
    (re.compile(r"gnu general public license\s+version\s+(\d)", re.IGNORECASE), "GPL-{0}.0"),
)
_LICENCE_HEAD_CHARS: Final = 400
"""Only the start of a licence text is read: its title is there."""


class RuntimePin(BaseModel):
    """One pinned runtime model."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    name: Annotated[str, Field(min_length=1, max_length=200)]
    digest: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    license: Annotated[str, Field(pattern=r"^[A-Za-z0-9.+-]{1,64}$")] = UNKNOWN_LICENCE


class RuntimePins(BaseModel):
    """The contents of `config/runtime-pins.yaml`."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    version: Literal[1] = 1
    models: tuple[RuntimePin, ...] = ()

    @model_validator(mode="after")
    def _unique(self) -> Self:
        names = [pin.name for pin in self.models]
        if len(set(names)) != len(names):
            raise ValueError("each model is pinned once")
        return self

    def digest_of(self, name: str) -> str | None:
        """The pinned digest of `name`, or None if it is not pinned."""
        return next((pin.digest for pin in self.models if pin.name == name), None)

    def pin_of(self, name: str) -> RuntimePin | None:
        """The pin of `name`, or None."""
        return next((pin for pin in self.models if pin.name == name), None)


def configured_models(config: ModelsConfig) -> frozenset[str]:
    """Every model `config/models.yaml` uses: the default and each enabled tier's."""
    tiers = {
        settings.model
        for settings in config.tiers.values()
        if not isinstance(settings, DisabledTier)
    }
    return frozenset({config.default_model, *tiers})


def runtime_digests(client: httpx.Client) -> dict[str, str]:
    """The digest the local runtime reports for each installed model.

    Raises:
        httpx.HTTPError: The runtime cannot be reached or answered with an error.
    """
    tags = client.get("/api/tags").raise_for_status().json()
    digests: dict[str, str] = {}
    for model in tags.get("models", []) if isinstance(tags, dict) else []:
        name, digest = model.get("name"), model.get("digest")
        if isinstance(name, str) and isinstance(digest, str) and _DIGEST.fullmatch(digest):
            digests[name] = f"sha256:{digest}"
    return digests


def licence_from_text(text: str) -> str:
    """An SPDX-like name for a licence text, from its title; `unknown` when not recognised."""
    head = text[:_LICENCE_HEAD_CHARS]
    for pattern, name in _LICENCES:
        found = pattern.search(head)
        if found is not None:
            return name.format(*found.groups())
    return UNKNOWN_LICENCE


def pin_models(
    client: httpx.Client, models: frozenset[str], previous: RuntimePins
) -> tuple[RuntimePins, tuple[str, ...]]:
    """Pin each of `models` to the digest the runtime reports now; say what changed.

    Raises:
        httpx.HTTPError: The runtime cannot be reached or answered with an error.
    """
    digests = runtime_digests(client)
    pins: list[RuntimePin] = []
    changes: list[str] = []
    for name in sorted(models):
        digest = digests.get(name)
        if digest is None:
            changes.append(f"{name}: not installed, not pinned")
            continue
        shown = client.post("/api/show", json={"model": name}).raise_for_status().json()
        text = shown.get("license") if isinstance(shown, dict) else None
        licence = licence_from_text(text if isinstance(text, str) else "")
        pins.append(RuntimePin(name=name, digest=digest, license=licence))
        before = previous.digest_of(name)
        if before is None:
            changes.append(f"{name}: pinned")
        elif before != digest:
            changes.append(f"{name}: digest changed")
        else:
            changes.append(f"{name}: unchanged")
    return RuntimePins(models=tuple(pins)), tuple(changes)


def load_runtime_pins(path: Path) -> RuntimePins:
    """Load the pins; none when the file is absent.

    Raises:
        ValueError: The file is not valid runtime pins (never quoting it).
    """
    if not path.exists():
        return RuntimePins()
    try:
        return RuntimePins.model_validate(read_document(path), strict=False)
    except (DocumentError, ValidationError):
        pass
    raise ValueError(f"{RUNTIME_PINS_FILENAME} is not valid runtime pins")


def write_runtime_pins(path: Path, pins: RuntimePins) -> None:
    """Write `pins`, with a header saying how they were made."""
    body = yaml.safe_dump(pins.model_dump(mode="json"), sort_keys=False)
    path.write_text(
        "# Written by `orvane models pin`: the digest Ollama reports for each configured model.\n"
        "# The self-audit fails if a model's weights change under the same name (U20).\n" + body,
        encoding="utf-8",
    )
