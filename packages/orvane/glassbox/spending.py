"""Spending Guardrails: hard caps from config, and approval for anything that costs money (63).

A tool declares what it spends (`orvane.action.spend`). Before it runs, `SpendingGuard` checks
the amount against the budget in `config/spending.yaml`:

- over the daily or monthly cap: refused, whatever the tier, the mode or an approval;
- any spend at all: an approval is needed, even for a tier 1 tool;
- above `code_above_minor`: the approval needs the code factor;
- in another currency than the budget's, or with an unreadable amount: refused.

The shipped budget is zero, so nothing spends until the user sets one. What was spent is
recorded in each action's plaintext metadata and summed here per UTC day and month; a forget does
not shred metadata, so forgetting can never reset a budget.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Final, Self, final

from pydantic import BaseModel, ConfigDict, Field

from orvane.action.event_types import ACTION_EXECUTED_EVENT_TYPE, ActionExecutedMeta
from orvane.action.manifest import ToolManifest
from orvane.action.spend import CurrencyCode, SpendAmountError, SpendKind, spend_amount
from orvane.action.types import Args
from orvane.common.clock import Clock
from orvane.common.documents import read_document
from orvane.glassbox.errors import SpendingCapError, SpendingError
from orvane.kernel.events import OpenedEvent
from orvane.kernel.ledger import Ledger
from orvane.kernel.projections.rebuild import ProjectionRunner, View

SPENDING_CONFIG_FILENAME: Final = "spending.yaml"

Minor = Annotated[int, Field(ge=0)]


class SpendingConfig(BaseModel):
    """The budget: caps in minor units of one currency."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    currency: CurrencyCode
    daily_cap_minor: Minor
    monthly_cap_minor: Minor
    code_above_minor: Minor
    """A single spend above this needs the code shown on the Orvane screen."""

    @classmethod
    def load(cls, path: Path) -> Self:
        """Read the budget from `path`; a missing file means nothing may be spent.

        Raises:
            DocumentError: The file exists but is not a valid document.
            ValidationError: It does not describe a budget.
        """
        if not path.is_file():
            return cls.model_validate(NO_BUDGET)
        return cls.model_validate(read_document(path))


NO_BUDGET: Final = {
    "currency": "USD",
    "daily_cap_minor": 0,
    "monthly_cap_minor": 0,
    "code_above_minor": 0,
}
"""The budget when none is configured: nothing at all may be spent."""


@final
class SpendProjection:
    """What was spent, per currency, per UTC day and month."""

    def __init__(self) -> None:
        """Start with nothing spent."""
        self._days: defaultdict[tuple[str, date], int] = defaultdict(int)
        self._months: defaultdict[tuple[str, int, int], int] = defaultdict(int)

    def apply(self, event: OpenedEvent) -> None:
        """Add an action's spend; its metadata survives a forget, so neither does the spend."""
        sealed = event.record.event
        if sealed.type != ACTION_EXECUTED_EVENT_TYPE:
            return
        meta = ActionExecutedMeta.model_validate(dict(sealed.meta))
        if not meta.spent_minor or meta.currency is None:
            return
        day = datetime.fromtimestamp(sealed.ts_us / 1_000_000, tz=UTC).date()
        self._days[(meta.currency, day)] += meta.spent_minor
        self._months[(meta.currency, day.year, day.month)] += meta.spent_minor

    def on_day(self, currency: str, day: date) -> int:
        """Return what was spent in `currency` on UTC `day`."""
        return self._days[(currency, day)]

    def in_month(self, currency: str, day: date) -> int:
        """Return what was spent in `currency` in the UTC month of `day`."""
        return self._months[(currency, day.year, day.month)]


@final
class SpendingGuard:
    """Checks every spend against the budget before it happens."""

    def __init__(self, config: SpendingConfig, ledger: Ledger, *, clock: Clock) -> None:
        """Hold the budget, and follow what was spent in `ledger`; `clock` says what today is."""
        self.config = config
        self._clock = clock
        self._view: View[SpendProjection] = View(SpendProjection)
        self._runner = ProjectionRunner(ledger, [self._view])

    async def check(self, manifest: ToolManifest, args: Args) -> int:
        """Return what running `manifest`'s tool with `args` would spend, if the budget allows it.

        Raises:
            SpendingError: The amount cannot be read, or it is in another currency.
            SpendingCapError: It would go over the daily or monthly cap.
        """
        declaration = manifest.spend
        if declaration.kind is SpendKind.NONE:
            return 0
        if declaration.currency != self.config.currency:
            raise SpendingError("that spends a currency the budget is not in")
        try:
            amount = spend_amount(declaration, args)
        except SpendAmountError:
            raise SpendingError("the amount to spend cannot be read") from None
        await self._runner.catch_up()
        spent = self._view.current
        today = self._clock.now().astimezone(UTC).date()
        if spent.on_day(self.config.currency, today) + amount > self.config.daily_cap_minor:
            raise SpendingCapError("day")
        if spent.in_month(self.config.currency, today) + amount > self.config.monthly_cap_minor:
            raise SpendingCapError("month")
        return amount

    def needs_code(self, amount: int) -> bool:
        """Whether a spend of `amount` needs the code factor, not just a typed yes."""
        return amount > self.config.code_above_minor

    def describe(self, amount: int) -> str:
        """Say what a spend costs, in major units with two decimals."""
        return f"It costs {amount / 100:.2f} {self.config.currency}."
