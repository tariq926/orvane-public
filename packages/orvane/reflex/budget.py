"""A counted work budget, so the reflex layer's latency bound is a fact rather than a hope.

Every unit of matching work (one template state, one group alternative, one slot width, one app
name compared) spends one unit. Bounds on templates, packs and apps keep normal work far below the
budget; hostile packs or huge app lists exhaust it, and the utterance then falls through to
cognition instead of stalling the reflex path.
"""

from __future__ import annotations

from typing import Final, final

from orvane.reflex.errors import WorkBudgetExceededError

UTTERANCE_BUDGET: Final = 50_000
"""Work units one utterance may spend; tens of milliseconds at most on one core."""


@final
class WorkBudget:
    """Units of work left. Not thread-safe: one budget serves one utterance or one check."""

    def __init__(self, units: int) -> None:
        """Start with `units` of work.

        Raises:
            ValueError: If `units` is not positive.
        """
        if units <= 0:
            raise ValueError("a work budget must be positive")
        self._left = units

    @property
    def left(self) -> int:
        """Units still available."""
        return self._left

    def spend(self, units: int = 1) -> None:
        """Spend `units` of work.

        Raises:
            WorkBudgetExceededError: If fewer than `units` remain; the budget is then exhausted.
        """
        if units > self._left:
            self._left = 0
            raise WorkBudgetExceededError("the reflex work budget is exhausted")
        self._left -= units
