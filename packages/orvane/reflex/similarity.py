"""Edit distance with a cutoff, whose work is exactly the cells it computes.

Fuzzy app-name matching must stay within the reflex layer's work budget whatever the names
contain. `difflib`'s ratio costs far more on repetitive text than on ordinary text, so its cost
cannot be charged honestly in advance. A banded Levenshtein distance (Ukkonen) computes at most
`2 * limit + 1` cells per row, does the same constant work per cell whatever the characters, and
stops as soon as every cell in a row exceeds the limit; charging one unit per cell is therefore
exact.
"""

from __future__ import annotations

from orvane.reflex.budget import WorkBudget


def bounded_edit_distance(first: str, second: str, limit: int, budget: WorkBudget) -> int:
    """Return the Levenshtein distance of `first` and `second` if it is at most `limit`.

    Otherwise return `limit + 1`. Each cell computed spends one unit of `budget`.

    Raises:
        ValueError: If `limit` is negative.
        WorkBudgetExceededError: If `budget` runs out.
    """
    if limit < 0:
        raise ValueError("the distance limit cannot be negative")
    shorter, longer = sorted((first, second), key=len)
    over = limit + 1
    if len(longer) - len(shorter) > limit:
        return over
    previous = [column if column <= limit else over for column in range(len(longer) + 1)]
    for row, char in enumerate(shorter, start=1):
        low = max(1, row - limit)
        high = min(len(longer), row + limit)
        budget.spend(high - low + 1)
        current = [over] * (len(longer) + 1)
        current[0] = row if row <= limit else over
        for column in range(low, high + 1):
            substitution = previous[column - 1] + (char != longer[column - 1])
            current[column] = min(substitution, previous[column] + 1, current[column - 1] + 1, over)
        if min(current[low - 1 : high + 1]) > limit:
            return over
        previous = current
    return min(previous[len(longer)], over)
