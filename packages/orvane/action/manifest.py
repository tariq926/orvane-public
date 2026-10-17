"""Tool manifests: risk, reversibility and postconditions every action declares."""

from __future__ import annotations

from typing import Annotated, Final, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from orvane.action.errors import ManifestError
from orvane.action.spend import SpendDeclaration
from orvane.kernel.risk import ActionSafety, Reversibility, RiskTier
from orvane.kernel.taint import ARGUMENT_SINKS, Sink


def _argument_sink(value: object) -> Sink:
    if isinstance(value, Sink):
        sink = value
    elif isinstance(value, str) and value in {member.value for member in Sink}:
        sink = Sink(value)
    else:
        raise TypeError("an argument's sink must be one of the declared sinks")
    if sink not in ARGUMENT_SINKS:
        raise TypeError("an argument cannot be a display or speech sink")
    return sink


ArgumentSink = Annotated[Sink, BeforeValidator(_argument_sink)]


def _coerce_tier(value: object) -> RiskTier:
    if isinstance(value, RiskTier):
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("risk tier must be an integer from 0 to 4")
    return RiskTier(value)


def _coerce_reversibility(value: object) -> Reversibility:
    if isinstance(value, Reversibility):
        return value
    if not isinstance(value, str):
        raise TypeError("reversibility must be R0, R1, R2 or R3")
    return Reversibility(value)


MAX_TOOL_ID_CHARS: Final = 64
MAX_POSTCONDITION_CHARS: Final = 256
MAX_DESCRIPTION_CHARS: Final = 512


class ToolManifest(BaseModel):
    """One native tool as shipped in `orvane/action/manifests/`.

    Field names match blueprint 34.4 tool entries and embed `ActionSafety` unchanged.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    id: Annotated[str, Field(min_length=3, max_length=MAX_TOOL_ID_CHARS)]
    description: Annotated[str, Field(min_length=1, max_length=MAX_DESCRIPTION_CHARS)]
    risk: Annotated[RiskTier, BeforeValidator(_coerce_tier)]
    reversibility: Annotated[Reversibility, BeforeValidator(_coerce_reversibility)]
    postcondition: Annotated[str, Field(min_length=1, max_length=MAX_POSTCONDITION_CHARS)]
    spend: SpendDeclaration
    """What running it costs; required, so no tool can spend without saying so (ADR 0023)."""
    arguments: dict[Annotated[str, Field(pattern=r"^[a-z][a-z_]{0,31}$")], ArgumentSink]
    """Each argument's sink, for the flow policy; required, even when empty (ADR 0029)."""

    @model_validator(mode="after")
    def _consistent_safety(self) -> Self:
        ActionSafety(risk=self.risk, reversibility=self.reversibility)
        return self

    @classmethod
    def from_document(cls, document: object, *, source: str) -> Self:
        """Parse a manifest document loaded by `orvane.common.documents`.

        Raises:
            ManifestError: If the document is not a valid manifest.
        """
        if not isinstance(document, dict):
            raise ManifestError(f"{source}: a manifest must be a mapping")
        try:
            return cls.model_validate(document, strict=True)
        except (KeyError, TypeError, ValueError) as err:
            raise ManifestError(f"{source}: {err}") from None

    @property
    def safety(self) -> ActionSafety:
        """Risk and reversibility as one declaration."""
        return ActionSafety(risk=self.risk, reversibility=self.reversibility)
