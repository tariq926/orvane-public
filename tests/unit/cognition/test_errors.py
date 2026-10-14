"""Model errors can be re-issued for a tier without anything chained to them."""

import pytest

from orvane.cognition import errors
from orvane.cognition.errors import ModelError

ERROR_TYPES = [ModelError, *ModelError.__subclasses__()]


def test_every_model_error_kind_is_covered():
    defined = {
        value
        for value in vars(errors).values()
        if isinstance(value, type) and issubclass(value, ModelError)
    }
    assert defined == set(ERROR_TYPES)


@pytest.mark.parametrize("error_type", ERROR_TYPES)
def test_in_tier_keeps_the_kind_and_names_the_tier(error_type):
    try:
        raise error_type("the runtime failed") from ValueError("hidden")
    except ModelError as original:
        reissued = original.in_tier("router")
    assert type(reissued) is error_type
    assert str(reissued) == "router tier: the runtime failed"
    assert reissued.__cause__ is None
    assert reissued.__context__ is None
    assert reissued.__traceback__ is None
