"""Time as an injected dependency.

Code that needs the current time takes a `Clock` in its constructor instead of calling
`datetime.now()`, so tests can control time exactly and nothing depends on the wall clock.
Persisted timestamps are integer microseconds since the Unix epoch: exact, timezone-free and
stable under hashing, unlike floats.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Final, Protocol

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_ONE_MICROSECOND: Final = timedelta(microseconds=1)


class Clock(Protocol):
    """Source of the current time."""

    def now(self) -> datetime:
        """Return the current time as a timezone-aware datetime."""
        ...


class SystemClock:
    """The real wall clock, in UTC."""

    def now(self) -> datetime:
        """Return the current UTC time."""
        return datetime.now(UTC)


class MonotonicClock(Protocol):
    """Source of elapsed time for measuring durations; unaffected when the wall clock is set."""

    def monotonic_ns(self) -> int:
        """Return a reading in nanoseconds; only differences between readings are meaningful."""
        ...


class SystemMonotonicClock:
    """The operating system's monotonic clock."""

    def monotonic_ns(self) -> int:
        """Return the current monotonic reading in nanoseconds."""
        return time.monotonic_ns()


def to_epoch_us(moment: datetime) -> int:
    """Convert an aware datetime to integer microseconds since the Unix epoch.

    Args:
        moment: A timezone-aware datetime.

    Returns:
        Microseconds since 1970-01-01T00:00:00Z, computed without floating point.

    Raises:
        ValueError: If `moment` is naive, because its instant would be ambiguous.
    """
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return (moment - _EPOCH) // _ONE_MICROSECOND


def from_epoch_us(epoch_us: int) -> datetime:
    """Convert integer microseconds since the Unix epoch to an aware UTC datetime."""
    return _EPOCH + timedelta(microseconds=epoch_us)
