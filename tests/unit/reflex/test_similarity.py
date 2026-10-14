"""Bounded edit distance: exact within the cutoff, and charged by the cells it computes."""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from orvane.reflex.budget import WorkBudget
from orvane.reflex.errors import WorkBudgetExceededError
from orvane.reflex.similarity import bounded_edit_distance

LARGE = 10**9

texts = st.text(alphabet="abc ", max_size=24)


def levenshtein(first: str, second: str) -> int:
    """The textbook full-table distance, as the reference."""
    previous = list(range(len(second) + 1))
    for row, char in enumerate(first, start=1):
        current = [row]
        for column, other in enumerate(second, start=1):
            current.append(
                min(previous[column - 1] + (char != other), previous[column] + 1, current[-1] + 1)
            )
        previous = current
    return previous[-1]


@given(texts, texts, st.integers(min_value=0, max_value=30))
def test_the_distance_is_exact_within_the_limit_and_capped_beyond(
    first: str, second: str, limit: int
) -> None:
    expected = levenshtein(first, second)
    result = bounded_edit_distance(first, second, limit, WorkBudget(LARGE))
    assert result == (expected if expected <= limit else limit + 1)


@given(texts, texts, st.integers(min_value=0, max_value=30))
def test_work_never_exceeds_the_band(first: str, second: str, limit: int) -> None:
    budget = WorkBudget(LARGE)
    bounded_edit_distance(first, second, limit, budget)
    assert LARGE - budget.left <= (2 * limit + 1) * min(len(first), len(second))


@given(texts, texts, st.integers(min_value=0, max_value=30))
def test_the_distance_is_symmetric_in_result_and_work(first: str, second: str, limit: int) -> None:
    forward, backward = WorkBudget(LARGE), WorkBudget(LARGE)
    assert bounded_edit_distance(first, second, limit, forward) == bounded_edit_distance(
        second, first, limit, backward
    )
    assert forward.left == backward.left


def test_lengths_too_far_apart_cost_nothing() -> None:
    budget = WorkBudget(1)
    assert bounded_edit_distance("a" * 10, "a" * 13, 2, budget) == 3
    assert budget.left == 1


def test_an_empty_text_is_as_far_as_the_other_is_long() -> None:
    budget = WorkBudget(1)
    assert bounded_edit_distance("", "abc", 3, budget) == 3
    assert bounded_edit_distance("abc", "", 2, budget) == 3
    assert budget.left == 1


def test_work_stops_once_every_cell_in_a_row_is_beyond_the_limit() -> None:
    budget = WorkBudget(LARGE)
    assert bounded_edit_distance("a" * 100, "b" * 100, 1, budget) == 2
    assert LARGE - budget.left == 2 + 3  # rows one and two, then every cell exceeds the limit


def test_running_out_of_budget_raises() -> None:
    with pytest.raises(WorkBudgetExceededError):
        bounded_edit_distance("ab" * 50, "ba" * 50, 10, WorkBudget(50))


def test_a_negative_limit_is_refused() -> None:
    with pytest.raises(ValueError, match="negative"):
        bounded_edit_distance("a", "a", -1, WorkBudget(LARGE))
