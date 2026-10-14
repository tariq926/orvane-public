from datetime import UTC, datetime, timedelta, timezone

import pytest

from orvane.common.clock import SystemClock, SystemMonotonicClock, from_epoch_us, to_epoch_us


def test_system_clock_returns_aware_utc_time():
    assert SystemClock().now().tzinfo is UTC


def test_system_monotonic_clock_never_goes_backwards():
    clock = SystemMonotonicClock()
    readings = [clock.monotonic_ns() for _ in range(100)]

    assert readings == sorted(readings)
    assert all(isinstance(reading, int) for reading in readings)


def test_epoch_microseconds_round_trip_exactly():
    moment = datetime(2026, 10, 14, 9, 30, 15, 123456, tzinfo=UTC)

    assert from_epoch_us(to_epoch_us(moment)) == moment


def test_epoch_microseconds_are_timezone_independent():
    utc = datetime(2026, 1, 1, 12, tzinfo=UTC)
    nairobi = utc.astimezone(timezone(timedelta(hours=3)))

    assert to_epoch_us(utc) == to_epoch_us(nairobi)


def test_epoch_zero_is_zero():
    assert to_epoch_us(datetime(1970, 1, 1, tzinfo=UTC)) == 0


def test_naive_datetime_is_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        to_epoch_us(datetime(2026, 1, 1))  # noqa: DTZ001 - the naive value is the point of the test
