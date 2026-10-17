"""Ledger schemas for `action.executed` (ADR 0008) and `action.unverified` (ADR 0018)."""

from __future__ import annotations

from typing import Annotated, Final, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, JsonValue, StringConstraints

from orvane.action.spend import CurrencyCode
from orvane.action.types import Rollback
from orvane.kernel.risk import Reversibility, RiskTier

ACTION_EXECUTED_EVENT_TYPE: Final = "action.executed"
ACTION_UNVERIFIED_EVENT_TYPE: Final = "action.unverified"
MAX_CHECK_CHARS: Final = 256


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


def _coerce_rollback(value: object) -> Rollback:
    if isinstance(value, Rollback):
        return value
    if not isinstance(value, str):
        raise TypeError("rollback must be one of the rollback outcomes")
    return Rollback(value)


_TOOL_ID_PATTERN: Final = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$"
ToolIdField = Annotated[
    str,
    StringConstraints(pattern=_TOOL_ID_PATTERN, min_length=3, max_length=64),
]


class ActionExecutedMeta(BaseModel):
    """Plaintext metadata for an executed action (structural only).

    `compensating` and `commits` say why it ran (`RunRole`); both are false for a requested
    action. `commits` (ADR 0020) and `spent_minor` and `currency` (ADR 0023) have defaults, so
    events written before them validate unchanged. Spend is metadata on purpose: a forget does
    not shred it, so forgetting can never reset a budget.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    tool: ToolIdField
    risk: Annotated[RiskTier, BeforeValidator(_coerce_tier)]
    reversibility: Annotated[Reversibility, BeforeValidator(_coerce_reversibility)]
    compensating: bool = False
    commits: bool = False
    spent_minor: Annotated[int, Field(ge=0)] = 0
    """What it spent, in minor units of `currency` (Spending Guardrails, ADR 0023)."""
    currency: CurrencyCode | None = None
    method: Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")] | None = None
    """The second method it ran on (U4 ladder); absent for the tool's first method."""


class InvocationRecord(BaseModel):
    """An encrypted invocation stored on an event: an undo, or a held action's commit."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    tool: ToolIdField
    args: JsonValue

    @classmethod
    def from_invocation(cls, tool: str, args: JsonValue) -> Self:
        """Build the record of one tool invocation."""
        return cls(tool=tool, args=args)


class ActionExecutedPayload(BaseModel):
    """Encrypted payload: what ran, what it returned, and for a held action its commit.

    `commit` was added for the Outbox (ADR 0020); events written before it have none.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    tool: ToolIdField
    args: JsonValue
    result: JsonValue
    commit: InvocationRecord | None = None


class ActionUnverifiedMeta(BaseModel):
    """Plaintext metadata for an action whose postcondition did not hold (structural only)."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    tool: ToolIdField
    risk: Annotated[RiskTier, BeforeValidator(_coerce_tier)]
    reversibility: Annotated[Reversibility, BeforeValidator(_coerce_reversibility)]
    compensating: bool
    rollback: Annotated[Rollback, BeforeValidator(_coerce_rollback)]


class ActionUnverifiedPayload(BaseModel):
    """Encrypted payload: which postcondition failed, in Orvane's own words."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    tool: ToolIdField
    check: Annotated[str, StringConstraints(min_length=1, max_length=MAX_CHECK_CHARS)]
