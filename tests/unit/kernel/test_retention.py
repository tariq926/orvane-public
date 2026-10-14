from datetime import timedelta

import pytest

from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import Forgotten, NewEvent
from orvane.kernel.retention import DEFAULT_MAX_WAIT, RetentionKeeper


def event(data_class: DataClass) -> NewEvent:
    return NewEvent(
        session="ses_1", actor="user", type="chat.message", data_class=data_class, payload="x"
    )


class KeeperStoppedError(Exception):
    """Raised by the fake sleep to end `RetentionKeeper.run`."""


class FakeSleep:
    """Advances the fake clock instead of waiting, and stops after a number of naps."""

    def __init__(self, clock, naps: int) -> None:
        self.clock = clock
        self.naps = naps
        self.delays: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.delays.append(seconds)
        if len(self.delays) == self.naps:
            raise KeeperStoppedError
        self.clock.advance(timedelta(seconds=seconds))


async def test_waits_until_the_next_key_expires(ledger, clock):
    ledger.append(event(DataClass.SENSITIVE))
    clock.advance(timedelta(days=7) - timedelta(seconds=10))

    delay = await RetentionKeeper(ledger, clock).enforce()

    assert delay == timedelta(seconds=10)


async def test_never_waits_longer_than_max_wait(ledger, clock):
    ledger.append(event(DataClass.SENSITIVE))

    delay = await RetentionKeeper(ledger, clock, max_wait=timedelta(seconds=30)).enforce()

    assert delay == timedelta(seconds=30)


async def test_waits_max_wait_when_nothing_expires(ledger, clock):
    ledger.append(event(DataClass.PUBLIC))

    assert await RetentionKeeper(ledger, clock).enforce() == DEFAULT_MAX_WAIT


async def test_enforcing_shreds_expired_keys(ledger, clock):
    ledger.append(event(DataClass.SENSITIVE))
    clock.advance(timedelta(days=7))

    await RetentionKeeper(ledger, clock).enforce()

    assert ledger.head_seq() == 2
    assert isinstance(next(ledger.iter_events()).content, Forgotten)


async def test_run_enforces_on_schedule_until_stopped(ledger, clock):
    ledger.append(event(DataClass.SENSITIVE))
    clock.advance(timedelta(days=7) - timedelta(seconds=5))
    sleep = FakeSleep(clock, naps=3)
    keeper = RetentionKeeper(ledger, clock, max_wait=timedelta(minutes=1), sleep=sleep)

    with pytest.raises(KeeperStoppedError):
        await keeper.run()

    assert sleep.delays == [5.0, 60.0, 60.0]
    assert [e.record.event.type for e in ledger.iter_events()] == ["chat.message", "redaction"]


def test_max_wait_must_be_positive(ledger, clock):
    with pytest.raises(ValueError, match="max_wait"):
        RetentionKeeper(ledger, clock, max_wait=timedelta(0))
