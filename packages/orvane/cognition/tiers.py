"""Model tiers and their configuration (blueprint U3; `config/models.yaml`).

Code asks for a tier, never a model: model names live only in the configuration file. The backend
must be on this machine, so its URL is required to be a loopback IP literal (ADR 0006).
"""

from __future__ import annotations

import ipaddress
import json
import re
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationError,
    model_validator,
)

from orvane.cognition.errors import ModelConfigError, TierDisabledError
from orvane.common.documents import DocumentError, read_document

_STRICT: Final = ConfigDict(frozen=True, extra="forbid", strict=True)

ModelName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/:-]{0,199}$")]
"""A model as the runtime names it, such as `qwen3:4b`."""

SystemUser = Annotated[str, StringConstraints(pattern=r"^[a-z_][a-z0-9_-]{0,31}$")]
"""A system account name, such as `ollama`."""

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


_URL_CHARACTERS: Final = re.compile(r"[!-~]+")
"""Printable ASCII without spaces: parsers disagree about whitespace and control characters."""

_HTTP_PORT: Final = 80

_NOT_LOOPBACK: Final = "must be an http URL with a loopback IP address"


def _is_loopback_literal(host: str) -> bool:
    """Whether `host` is an IPv4 address in 127.0.0.0/8 or exactly the IPv6 address `::1`.

    IPv4-mapped IPv6 addresses are refused: whether they count as loopback depends on the Python
    version, and the runtime never needs them.
    """
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv4Address):
        return address.is_loopback
    return address == ipaddress.IPv6Address("::1")


def _loopback_http_url(url: str) -> str:
    """Require an `http` URL whose host is a loopback IP literal and that has nothing else.

    A hostname is refused even if it is `localhost`, because name resolution could send it
    elsewhere. The URL must also mean the same to the HTTP client as to this check. Messages
    describe the rule, not the value.
    """
    if not _URL_CHARACTERS.fullmatch(url) or "%" in url:
        raise ValueError(_NOT_LOOPBACK)
    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None:
        raise ValueError("must not carry credentials")
    if parts.path not in ("", "/") or "?" in url or "#" in url:
        raise ValueError("must not have a path, query or fragment")
    try:
        port = parts.port
        client_host = httpx.URL(url).host
    except (ValueError, httpx.InvalidURL):
        port = 0
        client_host = ""
    host = parts.hostname or ""
    if (
        parts.scheme != "http"
        or not _is_loopback_literal(host)
        or client_host != host
        or port == 0
        or parts.netloc.endswith(":")
    ):
        raise ValueError(_NOT_LOOPBACK)
    return url


class OllamaSettings(BaseModel):
    """Where and how to reach the local Ollama runtime.

    Attributes:
        kind: The backend kind; only `ollama` exists.
        base_url: The runtime's address: `http` and a loopback IP literal.
        keep_alive: How long the runtime keeps a model loaded after a call.
        trusted_users: System accounts allowed to own the runtime's listening socket, besides
            the user running Orvane; a packaged Ollama runs as `ollama`.
    """

    model_config = _STRICT

    kind: Literal["ollama"]
    base_url: Annotated[str, AfterValidator(_loopback_http_url)]
    keep_alive: KeepAlive
    trusted_users: tuple[SystemUser, ...] = Field(max_length=8)

    @property
    def address(self) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
        """The loopback address the runtime is reached at."""
        return ipaddress.ip_address(httpx.URL(self.base_url).host)

    @property
    def port(self) -> int:
        """The port the runtime is reached at; HTTP's default if the URL names none."""
        return httpx.URL(self.base_url).port or _HTTP_PORT

    @property
    def origin(self) -> tuple[str, str, int]:
        """The scheme, host and port every request to the runtime must go to."""
        return ("http", httpx.URL(self.base_url).host, self.port)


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
        default_model: The model most tiers use. In the file it is the anchor tiers refer to;
            code reads models only through `tiers`, so it is validated as a name and no more.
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
        unreadable = str(err)
    else:
        return _validate(path, document)
    raise ModelConfigError(unreadable)


def _validate(path: Path, document: JsonValue) -> ModelsConfig:
    try:
        return ModelsConfig.model_validate_json(json.dumps(document), strict=True)
    except ValidationError as err:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or '(root)'}: {error['msg']}"
            for error in err.errors(include_url=False, include_input=False)
        )
    raise ModelConfigError(f"{path.name}: {problems}")
