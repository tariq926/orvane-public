"""How dangerous and how recoverable an action is (blueprint 13.2 and U19).

Two independent axes, both declared by every tool (AGENTS.md invariant 3):

- `RiskTier` says how much an action can affect: from observing (0) to forbidden (4).
- `Reversibility` says how it can be recovered from: undone exactly (R0), compensated (R1),
  held in the Outbox until it can no longer be cancelled (R2), or not at all (R3).

Policy (U8) derives approvals from the pair; this module only defines the vocabulary and rejects
declarations that contradict the tier definitions themselves.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import IntEnum, StrEnum
from types import MappingProxyType
from typing import Annotated, Final, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator


class RiskTier(IntEnum):
    """How much an action can affect the user's world, in increasing order."""

    OBSERVE = 0
    """Reads only: screen, files, state. Changes nothing."""
    REVERSIBLE = 1
    """Changes local state in a way Orvane can restore."""
    IMPACTFUL = 2
    """Changes that matter to the user but stay on the machine, such as installing software."""
    DESTRUCTIVE = 3
    """Destroys data or reaches the outside world: deleting, sending, paying, publishing."""
    FORBIDDEN = 4
    """Never performed, whoever asks."""


class Reversibility(StrEnum):
    """How an action can be recovered from once performed."""

    REVERSIBLE = "R0"
    """Exactly undoable from a snapshot or inverse operation."""
    COMPENSABLE = "R1"
    """Undoable by a compensating action that leaves a trace, such as moving mail back."""
    DELAYABLE = "R2"
    """Irreversible once done, so held in the Outbox where it can be cancelled until it is sent."""
    IRREVERSIBLE = "R3"
    """Cannot be recovered from."""


_CONSISTENT: Final[Mapping[RiskTier, frozenset[Reversibility]]] = MappingProxyType(
    {
        RiskTier.OBSERVE: frozenset({Reversibility.REVERSIBLE}),
        RiskTier.REVERSIBLE: frozenset({Reversibility.REVERSIBLE, Reversibility.COMPENSABLE}),
        RiskTier.IMPACTFUL: frozenset(Reversibility),
        RiskTier.DESTRUCTIVE: frozenset(Reversibility),
        RiskTier.FORBIDDEN: frozenset(Reversibility),
    }
)
"""Reversibility classes each tier can have by definition: an observation changes nothing, so it
is trivially R0, and a tier 1 action is one whose effect can be restored, so it is R0 or R1."""


def _integer_tier(value: object) -> object:
    """Accept only integers as tiers.

    Pydantic converts `True` and `False` to `1` and `0` for integer enums even in strict mode, and
    a boolean risk in a manifest is a mistake, never a tier.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("risk tier must be an integer from 0 to 4")  # noqa: TRY004
        # Pydantic turns ValueError, not TypeError, into a validation error for the field.
    return value


class ActionSafety(BaseModel):
    """The risk tier and reversibility class an action declares.

    Field names match tool manifests (blueprint 34.4), so manifests and `action.*` event metadata
    embed this model as is.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    risk: Annotated[RiskTier, Field(strict=False), BeforeValidator(_integer_tier)]
    reversibility: Annotated[Reversibility, Field(strict=False)]

    @model_validator(mode="after")
    def _consistent_with_tier(self) -> Self:
        if self.reversibility not in _CONSISTENT[self.risk]:
            raise ValueError(
                f"a tier {self.risk.value} action cannot be {self.reversibility.value}"
            )
        return self


UNDECLARED_ACTION_SAFETY: Final = ActionSafety(
    risk=RiskTier.IMPACTFUL, reversibility=Reversibility.IRREVERSIBLE
)
"""What an action that declares nothing is treated as (blueprint 34.2 `default_tier: 2`,
`default_reversibility: R3`): deny by default."""
