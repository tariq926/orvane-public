"""Edit distance with a cutoff, charged by the work it does.

Fuzzy app-name matching must stay within the reflex layer's work budget whatever the names
contain. `difflib`'s ratio costs far more on repetitive text than on ordinary text, so its cost
cannot be charged honestly in advance. A banded Levenshtein distance (Ukkonen) keeps only the
`2 * limit + 1` cells of each row that can stay within the limit, does the same constant work
per cell whatever the characters, and stops as soon as every cell in a row exceeds the limit.
Its time is therefore a fixed cost per call, a fixed cost per row and a fixed cost per cell, and
each is charged (calibrated by measurement, see `orvane.reflex.budget`).
"""

from __future__ import annotations

from typing import Final

from orvane.reflex.budget import WorkBudget

CALL_UNITS: Final = 6
"""Units charged per call, for ordering the texts and setting up the first row."""

ROW_UNITS: Final = 3
"""Units charged per row, on top of one unit per cell, for the row's setup and its exit test."""


def bounded_edit_distance(first: str, second: str, limit: int, budget: WorkBudget) -> int:
    """Return the Levenshtein distance of `first` and `second` if it is at most `limit`.

    Otherwise return `limit + 1`. Result and work are the same in either argument order.

    Raises:
        ValueError: If `limit` is negative.
        WorkBudgetExceededError: If `budget` runs out.
    """
    if limit < 0:
        raise ValueError("the distance limit cannot be negative")
    over = limit + 1
    if abs(len(first) - len(second)) > limit:
        return over
    budget.spend(CALL_UNITS)
    shorter, longer = sorted((first, second), key=lambda text: (len(text), text))
    width = 2 * limit + 1
    # Row `row` keeps columns `row - limit .. row + limit` at indices `1 .. width`; indices 0 and
    # `width + 1` are sentinels beyond the band, so every neighbour lookup is defined.
    previous = [over] * (width + 2)
    for column in range(min(limit, len(longer)) + 1):
        previous[limit + column + 1] = column
    for row, char in enumerate(shorter, start=1):
        shift = row - limit - 1  # column = index + shift
        low = max(1, 1 - shift)
        high = min(width, len(longer) - shift)
        budget.spend(ROW_UNITS + high - low + 1)
        current = [over] * (width + 2)
        if low > 1:
            current[low - 1] = row  # column 0: deleting the first `row` characters
        best = current[low - 1]
        for index in range(low, high + 1):
            value = min(
                previous[index] + (char != longer[index + shift - 1]),
                previous[index + 1] + 1,
                current[index - 1] + 1,
                over,
            )
            current[index] = value
            best = min(best, value)
        if best > limit:
            return over
        previous = current
    return previous[limit + len(longer) - len(shorter) + 1]
