from datetime import timedelta

import pytest

from orvane.kernel.data_classes import DataClass, RetentionPolicy
from orvane.kernel.errors import SecretDataRefusedError


def test_default_lifetimes_match_the_blueprint():
    policy = RetentionPolicy()

    assert policy.lifetime(DataClass.SENSITIVE) == timedelta(days=7)
    assert policy.lifetime(DataClass.PERSONAL) == timedelta(days=90)
    assert policy.lifetime(DataClass.PUBLIC) is None


def test_secret_data_has_no_lifetime_because_it_is_never_stored():
    with pytest.raises(SecretDataRefusedError):
        RetentionPolicy().lifetime(DataClass.SECRET)


def test_rotation_longer_than_a_lifetime_is_rejected():
    with pytest.raises(ValueError, match="rotation"):
        RetentionPolicy(sensitive=timedelta(hours=1), rotation=timedelta(hours=2))


@pytest.mark.parametrize(
    "overrides",
    [
        {"sensitive": timedelta(0)},
        {"personal": timedelta(seconds=-1)},
        {"public": timedelta(0)},
        {"rotation": timedelta(0)},
    ],
)
def test_non_positive_durations_are_rejected(overrides):
    with pytest.raises(ValueError, match="positive"):
        RetentionPolicy(**overrides)


def test_data_class_values_are_stable_strings():
    assert [member.value for member in DataClass] == ["public", "personal", "sensitive", "secret"]
