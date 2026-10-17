"""The flow policy: what untrusted values may reach which sinks (U7, blueprint 34.6, ADR 0029).

The policy document ships with the code (`flow_policy.yaml`), and the code holds a floor no
document can lower: paths, commands and payments never accept untrusted values; only the user's
own words are trusted, and another program's request is always an untrusted instruction; and an
allowed untrusted value going into a tier 2 or 3 tool still needs the user's confirmation.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from importlib.resources import files
from types import MappingProxyType
from typing import Final, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, ValidationError

from orvane.common.documents import DocumentError, load_document
from orvane.glassbox.errors import FlowPolicyError
from orvane.kernel.risk import RiskTier
from orvane.kernel.taint import Sink, Source, Taint

POLICY_FILENAME: Final = "flow_policy.yaml"


class Flow(StrEnum):
    """What happens to an untrusted value at a sink."""

    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


NEVER_UNTRUSTED: Final = frozenset({Sink.PATH, Sink.SHELL, Sink.PAYMENT})
"""Sinks that refuse untrusted values whatever the document says."""
TRUSTABLE: Final = frozenset({Source.USER_UTTERANCE, Source.CHANNEL_OWNER_TYPED})
"""The only sources a document may call trusted: the user's own words."""
CONFIRM_FROM: Final = RiskTier.IMPACTFUL
"""From this tier up, an allowed untrusted value still needs confirmation (blueprint U7.4)."""
_STRICTNESS: Final = (Taint.TRUSTED, Taint.UNTRUSTED, Taint.UNTRUSTED_INSTRUCTION)
_Key = TypeVar("_Key", Source, Sink)
_Rule = TypeVar("_Rule", Taint, Flow)


class _Document(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    version: Literal[1]
    sources: dict[str, str]
    sinks: dict[str, str]


@dataclass(frozen=True, slots=True)
class FlowPolicy:
    """A validated flow policy.

    Attributes:
        taints: Every source's taint.
        sinks: Every sink's rule for untrusted values.
    """

    taints: Mapping[Source, Taint]
    sinks: Mapping[Sink, Flow]

    def taint(self, sources: frozenset[Source]) -> Taint:
        """The taint of a value from `sources`: the strictest of theirs; trusted for none."""
        return max(
            (self.taints[source] for source in sources),
            key=_STRICTNESS.index,
            default=Taint.TRUSTED,
        )

    def decide(self, sink: Sink, sources: frozenset[Source], *, risk: RiskTier) -> Flow:
        """What happens to a value from `sources` going into `sink` of a tool of tier `risk`."""
        if self.taint(sources) is Taint.TRUSTED:
            return Flow.ALLOW
        flow = self.sinks[sink]
        if flow is Flow.ALLOW and risk >= CONFIRM_FROM:
            return Flow.CONFIRM
        return flow


def parse_flow_policy(text: str, *, source: str = POLICY_FILENAME) -> FlowPolicy:
    """Validate a flow policy document against the schema and the floor.

    Raises:
        FlowPolicyError: The document is malformed, incomplete, or loosens the floor.
    """
    try:
        document = _Document.model_validate(load_document(text, source=source), strict=True)
    except (DocumentError, ValidationError):
        document = None
    if document is None:
        raise FlowPolicyError(f"{source} is not a valid flow policy")
    taints = _complete(document.sources, Source, Taint, "source")
    sinks = _complete(document.sinks, Sink, Flow, "sink")
    for name, taint in taints.items():
        if taint is Taint.TRUSTED and name not in TRUSTABLE:
            raise FlowPolicyError(f"{name.value} may not be trusted")
    if taints[Source.MCP_CLIENT_REQUEST] is not Taint.UNTRUSTED_INSTRUCTION:
        raise FlowPolicyError("mcp_client_request must be an untrusted_instruction")
    for sink in NEVER_UNTRUSTED:
        if sinks[sink] is not Flow.DENY:
            raise FlowPolicyError(f"{sink.value} must deny untrusted values")
    return FlowPolicy(MappingProxyType(taints), MappingProxyType(sinks))


def shipped_flow_policy() -> FlowPolicy:
    """Load the flow policy that ships with Orvane.

    Raises:
        FlowPolicyError: It is invalid (a packaging error).
    """
    text = files("orvane.glassbox").joinpath(POLICY_FILENAME).read_text(encoding="utf-8")
    return parse_flow_policy(text)


def _complete(
    raw: dict[str, str], keys: type[_Key], values: type[_Rule], what: str
) -> dict[_Key, _Rule]:
    """Map every member of `keys` to a member of `values`, refusing missing or unknown ones."""
    known = {member.value for member in keys}
    if set(raw) != known:
        raise FlowPolicyError(f"the flow policy must name every {what}, and only those")
    allowed = {member.value for member in values}
    if any(value not in allowed for value in raw.values()):
        raise FlowPolicyError(f"the flow policy gives a {what} an unknown rule")
    return {keys(name): values(raw[name]) for name in sorted(known)}
