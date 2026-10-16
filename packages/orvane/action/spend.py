"""What a tool spends, declared in its manifest (Spending Guardrails, catalog 63, ADR 0023).

Every tool states whether it costs money, so a paid tool can never arrive unnoticed:

- `none`: it spends nothing (every tool shipped today).
- `metered`: each call costs `unit_cost_minor`, such as a paid API.
- `payment`: the argument named `amount_arg` holds the amount, such as a purchase.

Amounts are whole minor units (cents) of one ISO 4217 currency, never floats.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Final, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    model_validator,
)

from orvane.action.errors import ActionError

MAX_SPEND_MINOR: Final = 10**9
"""No single action may claim to spend more than this; a larger amount is refused as malformed."""

CurrencyCode = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


class SpendKind(StrEnum):
    """How a tool spends money."""

    NONE = "none"
    METERED = "metered"
    PAYMENT = "payment"


def _kind(value: object) -> SpendKind:
    """Accept a kind's name, as manifests are strictly validated and hold plain strings."""
    if isinstance(value, SpendKind):
        return value
    if not isinstance(value, str):
        raise TypeError("a spend kind must be none, metered or payment")
    return SpendKind(value)


class SpendAmountError(ActionError):
    """A spending tool's amount is missing, not a whole number, negative or implausibly large."""


class SpendDeclaration(BaseModel):
    """A manifest's `spend`: what running the tool costs."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    kind: Annotated[SpendKind, BeforeValidator(_kind)]
    currency: CurrencyCode | None = None
    unit_cost_minor: Annotated[int, Field(ge=0, le=MAX_SPEND_MINOR)] | None = None
    amount_arg: Annotated[str, Field(min_length=1, max_length=64)] | None = None

    @model_validator(mode="after")
    def _complete(self) -> Self:
        """Require exactly the fields the kind needs, so no cost is ever left implicit."""
        needs = {
            SpendKind.NONE: (False, False, False),
            SpendKind.METERED: (True, True, False),
            SpendKind.PAYMENT: (True, False, True),
        }[self.kind]
        has = (
            self.currency is not None,
            self.unit_cost_minor is not None,
            self.amount_arg is not None,
        )
        if has != needs:
            raise ValueError(f"a {self.kind} spend declares exactly the fields it needs")
        return self


def spend_amount(declaration: SpendDeclaration, args: Mapping[str, JsonValue]) -> int:
    """Return what running a tool with `args` spends, in minor units.

    Raises:
        SpendAmountError: The amount argument is missing, not a whole number, negative or above
            `MAX_SPEND_MINOR`.
    """
    match declaration.kind:
        case SpendKind.NONE:
            return 0
        case SpendKind.METERED:
            return declaration.unit_cost_minor or 0
        case SpendKind.PAYMENT:
            value = args.get(declaration.amount_arg or "")
            if not isinstance(value, int) or isinstance(value, bool):
                raise SpendAmountError("the amount to spend is not a whole number of minor units")
            if not 0 <= value <= MAX_SPEND_MINOR:
                raise SpendAmountError("the amount to spend is out of range")
            return value
