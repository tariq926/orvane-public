import pytest

from orvane.common.errors import OrvaneError


def test_orvane_error_is_an_exception() -> None:
    assert issubclass(OrvaneError, Exception)


def test_callers_can_catch_every_orvane_failure_with_one_handler() -> None:
    class ExampleError(OrvaneError):
        pass

    with pytest.raises(OrvaneError, match="boom"):
        raise ExampleError("boom")
