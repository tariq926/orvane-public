import pytest

from orvane.reflex.budget import WorkBudget
from orvane.reflex.errors import WorkBudgetExceededError


def test_spending_reduces_what_is_left() -> None:
    budget = WorkBudget(5)
    budget.spend()
    budget.spend(3)
    assert budget.left == 1
    budget.spend()
    assert budget.left == 0


def test_overspending_raises_and_exhausts_the_budget() -> None:
    budget = WorkBudget(5)
    with pytest.raises(WorkBudgetExceededError):
        budget.spend(6)
    assert budget.left == 0
    with pytest.raises(WorkBudgetExceededError):
        budget.spend()


@pytest.mark.parametrize("units", [0, -1])
def test_a_budget_must_be_positive(units: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        WorkBudget(units)
