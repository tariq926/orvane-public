from datetime import timedelta

import pytest

from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import LedgerClosedError, LedgerStorageError
from orvane.kernel.events import Forgotten, NewEvent
from orvane.kernel.retention import DEFAULT_MAX_WAIT, MIN_WAIT, RetentionKeeper
from orvane.kernel.shred import RedactionReceipt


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
        if self.clock is not None:
            self.clock.advance(timedelta(seconds=seconds))


class ScriptedLedger:
    """A `RetentionTarget` whose `enforce_retention` raises the scripted errors in turn."""

    def __init__(self, *errors: Exception) -> None:
        self.errors = list(errors)
        self.passes = 0

    def enforce_retention(self) -> RedactionReceipt:
        self.passes += 1
        if self.errors:
            raise self.errors.pop(0)
        return RedactionReceipt(key_ids=(), record=None, residue_cleared=True)

    def time_until_next_expiry(self) -> timedelta | None:
        return timedelta(seconds=7)


async def test_waits_until_the_next_key_expires(ledger, clock):
    ledger.append(event(DataClass.SENSITIVE))
    clock.advance(timedelta(days=7) - timedelta(seconds=10))

    delay = await RetentionKeeper(ledger).enforce()

    assert delay == timedelta(seconds=10)


async def test_never_waits_longer_than_max_wait(ledger):
    ledger.append(event(DataClass.SENSITIVE))

    delay = await RetentionKeeper(ledger, max_wait=timedelta(seconds=30)).enforce()

    assert delay == timedelta(seconds=30)


async def test_never_waits_less_than_min_wait(ledger, clock):
    ledger.append(event(DataClass.SENSITIVE))
    clock.advance(timedelta(days=7) - timedelta(microseconds=1))

    assert await RetentionKeeper(ledger).enforce() == MIN_WAIT


async def test_waits_max_wait_when_nothing_expires(ledger):
    ledger.append(event(DataClass.PUBLIC))

    assert await RetentionKeeper(ledger).enforce() == DEFAULT_MAX_WAIT


async def test_enforcing_shreds_expired_keys(ledger, clock):
    ledger.append(event(DataClass.SENSITIVE))
    clock.advance(timedelta(days=7))

    await RetentionKeeper(ledger).enforce()

    assert ledger.head_seq() == 2
    assert isinstance(next(ledger.iter_events()).content, Forgotten)


async def test_run_enforces_on_schedule_until_stopped(ledger, clock):
    ledger.append(event(DataClass.SENSITIVE))
    clock.advance(timedelta(days=7) - timedelta(seconds=5))
    sleep = FakeSleep(clock, naps=3)
    keeper = RetentionKeeper(ledger, max_wait=timedelta(minutes=1), sleep=sleep)

    with pytest.raises(KeeperStoppedError):
        await keeper.run()

    assert sleep.delays == [5.0, 60.0, 60.0]
    assert [e.record.event.type for e in ledger.iter_events()] == ["chat.message", "redaction"]


async def test_a_storage_failure_is_retried_after_max_wait():
    target = ScriptedLedger(LedgerStorageError("busy"))
    sleep = FakeSleep(None, naps=2)

    with pytest.raises(KeeperStoppedError):
        await RetentionKeeper(target, sleep=sleep).run()

    assert target.passes == 2
    assert sleep.delays == [DEFAULT_MAX_WAIT.total_seconds(), 7.0]


async def test_a_closed_ledger_ends_the_loop():
    target = ScriptedLedger(LedgerClosedError("closed"))

    await RetentionKeeper(target, sleep=FakeSleep(None, naps=1)).run()

    assert target.passes == 1


def test_max_wait_must_be_at_least_min_wait(ledger):
    with pytest.raises(ValueError, match="max_wait"):
        RetentionKeeper(ledger, max_wait=MIN_WAIT / 2)
