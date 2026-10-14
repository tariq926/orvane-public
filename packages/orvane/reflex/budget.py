"""A counted work budget, so the reflex layer's latency bound is a fact rather than a hope.

A unit is about a third of a microsecond on one core (0.32 to 0.36 measured across short, long,
random and repetitive inputs): one cell of a bounded edit distance, whose cost does not depend on
the text. Fixed costs per edit-distance call and row, per character-count bound and count, per
scored app name, and per grammar step (a template state, a group alternative, a slot width) are
charged in calibrated multiples of it.
Bounds on templates, packs and apps keep ordinary work below the budget at their maximums; hostile
packs or pathological app names exhaust it, and the utterance then falls through to cognition
instead of stalling the reflex path.
"""

from __future__ import annotations

from typing import Final, final

from orvane.reflex.errors import WorkBudgetExceededError

UTTERANCE_BUDGET: Final = 150_000
"""Work units one utterance may spend: about 50 milliseconds on one core."""

STEP_UNITS: Final = 3
"""Units charged per grammar step, which costs about three edit-distance cells."""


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
