"""Model tiers and their configuration (blueprint U3; `config/models.yaml`).

Code asks for a tier, never a model: model names live only in the configuration file. The backend
must be on this machine, so its URL is required to be a loopback IP literal (ADR 0006).
"""

from __future__ import annotations

import ipaddress
import json
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final, Literal
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from orvane.cognition.errors import ModelConfigError, TierDisabledError
from orvane.common.documents import DocumentError, read_document

_STRICT: Final = ConfigDict(frozen=True, extra="forbid", strict=True)

ModelName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/:-]{0,199}$")]
"""A model as the runtime names it, such as `qwen3:4b`."""

KeepAlive = Annotated[str, StringConstraints(pattern=r"^(?:0|[1-9][0-9]{0,5}[smh])$")]
"""How long the runtime keeps a model loaded after a call: `0`, or a count of s, m or h."""


class Tier(StrEnum):
    """A job a model does (blueprint U3). Reflex (T0) uses no model and is not a tier here."""

    ROUTER = "router"
    """T1: intent, entities and routing; must be fast."""
    REASONER = "reasoner"
    """T2: planning over handles, tool use, conversation."""
    DEEP = "deep"
    """T3: long research, coding, background missions; never blocks voice."""
    QUARANTINE = "quarantine"
    """TQ: reads untrusted content; typed outputs only, no tools."""
    VISION = "vision"
    """TV: screen understanding."""

    @property
    def actor(self) -> str:
        """The actor that this tier's Ledger events are attributed to."""
        return f"model:{self.value}"


def _loopback_http_url(url: str) -> str:
    """Require an `http` URL whose host is a loopback IP literal and that has nothing else.

    A hostname is refused even if it is `localhost`, because name resolution could send it
    elsewhere. Messages describe the rule, not the value.
    """
    try:
        parts = urlsplit(url)
        port_is_valid = parts.port is None or parts.port > 0
        address = ipaddress.ip_address(parts.hostname or "")
    except ValueError:
        raise ValueError("must be an http URL with a loopback IP address") from None
    if parts.scheme != "http" or not address.is_loopback or not port_is_valid:
        raise ValueError("must be an http URL with a loopback IP address")
    if parts.username is not None or parts.password is not None:
        raise ValueError("must not carry credentials")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("must not have a path, query or fragment")
    return url


class OllamaSettings(BaseModel):
    """Where and how to reach the local Ollama runtime.

    Attributes:
        kind: The backend kind; only `ollama` exists.
        base_url: The runtime's address: `http` and a loopback IP literal.
        keep_alive: How long the runtime keeps a model loaded after a call.
    """

    model_config = _STRICT

    kind: Literal["ollama"]
    base_url: Annotated[str, AfterValidator(_loopback_http_url)]
    keep_alive: KeepAlive


class TierSettings(BaseModel):
    """How one enabled tier calls its model.

    Attributes:
        model: The model the runtime serves for this tier.
        temperature: Sampling temperature; 0 is deterministic.
        num_ctx: Context window in tokens.
    """

    model_config = _STRICT

    model: ModelName
    temperature: float = Field(ge=0.0, le=2.0)
    num_ctx: int = Field(ge=512, le=1 << 20)


class DisabledTier(BaseModel):
    """A tier with no model yet, written `model: null`."""

    model_config = _STRICT

    model: None


class ModelsConfig(BaseModel):
    """The contents of `config/models.yaml`.

    Attributes:
        backend: The model runtime.
        default_model: The model most tiers use; in the file it is the anchor tiers refer to.
        tiers: Settings for every tier; each one must be present, enabled or disabled.
    """

    model_config = _STRICT

    backend: OllamaSettings
    default_model: ModelName
    tiers: dict[Tier, TierSettings | DisabledTier]

    @model_validator(mode="after")
    def _every_tier_is_declared(self) -> ModelsConfig:
        missing = sorted(tier.value for tier in Tier if tier not in self.tiers)
        if missing:
            raise ValueError(f"tiers missing: {', '.join(missing)}")
        return self

    def settings(self, tier: Tier) -> TierSettings:
        """Return the settings of `tier`.

        Raises:
            TierDisabledError: If the tier has no model configured.
        """
        settings = self.tiers[tier]
        if isinstance(settings, DisabledTier):
            raise TierDisabledError(f"the {tier.value} tier has no model configured")
        return settings


def load_models_config(path: Path) -> ModelsConfig:
    """Strictly load the model configuration at `path`.

    Blocking file I/O: async callers should run it in a worker thread.

    Raises:
        ModelConfigError: If the file is unreadable, ambiguous or invalid. Validation problems are
            reported by location and rule, never by value.
    """
    try:
        document = read_document(path)
    except DocumentError as err:
        raise ModelConfigError(str(err)) from None
    try:
        return ModelsConfig.model_validate_json(json.dumps(document), strict=True)
    except ValidationError as err:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or '(root)'}: {error['msg']}"
            for error in err.errors(include_url=False, include_input=False)
        )
        raise ModelConfigError(f"{path.name}: {problems}") from None
