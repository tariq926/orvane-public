import asyncio
import logging
import threading
from datetime import timedelta

import pytest

from orvane.kernel.bus import EventBus
from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import LedgerClosedError
from orvane.kernel.events import Forgotten, NewEvent, Revealed, SessionId, SubjectId

TIMEOUT = 5


def event(session="ses_1", **overrides) -> NewEvent:
    fields = {
        "session": session,
        "actor": "user",
        "type": "chat.message",
        "data_class": DataClass.PERSONAL,
        "payload": {"text": "hi"},
    }
    fields.update(overrides)
    return NewEvent(**fields)


async def take(subscription, count):
    async def collect():
        return [await anext(subscription) for _ in range(count)]

    return await asyncio.wait_for(collect(), TIMEOUT)


async def test_subscriber_receives_appended_events_in_order(ledger):
    bus = EventBus(ledger)
    subscription = bus.subscribe()

    records = [await bus.append(event(payload=n)) for n in range(3)]

    received = await take(subscription, 3)
    assert [o.record for o in received] == records
    assert [o.content.payload for o in received] == [0, 1, 2]
    bus.close()


async def test_late_subscriber_catches_up_from_a_position(ledger):
    bus = EventBus(ledger)
    for n in range(5):
        await bus.append(event(payload=n))

    received = await take(bus.subscribe(after_seq=2), 3)

    assert [o.record.seq for o in received] == [3, 4, 5]
    bus.close()


async def test_events_written_directly_to_the_ledger_from_other_threads_are_delivered(ledger):
    bus = EventBus(ledger)
    subscription = bus.subscribe()

    writers = [
        threading.Thread(target=lambda: [ledger.append(event()) for _ in range(10)])
        for _ in range(3)
    ]
    for writer in writers:
        writer.start()

    received = await take(subscription, 30)
    for writer in writers:
        writer.join()

    assert [o.record.seq for o in received] == list(range(1, 31))
    bus.close()


async def test_session_filter_only_delivers_that_session(ledger):
    bus = EventBus(ledger)
    subscription = bus.subscribe(session=SessionId("ses_b"))

    for session in ["ses_a", "ses_b", "ses_a", "ses_b"]:
        await bus.append(event(session=session))

    received = await take(subscription, 2)
    assert [o.record.seq for o in received] == [2, 4]
    bus.close()


async def test_redactions_from_forgetting_and_retention_reach_subscribers(ledger, clock):
    bus = EventBus(ledger)
    subscription = bus.subscribe()
    await bus.append(event())
    await bus.append(event(session="ses_2", data_class=DataClass.SENSITIVE))

    await asyncio.to_thread(
        ledger.forget_subject, SubjectId("ses_1"), session=SessionId("ses_1"), actor="user"
    )
    clock.advance(timedelta(days=7))
    await asyncio.to_thread(ledger.enforce_retention)

    received = await take(subscription, 4)
    assert [o.record.event.type for o in received] == [
        "chat.message",
        "chat.message",
        "redaction",
        "redaction",
    ]
    bus.close()


async def test_each_subscription_receives_every_event(ledger):
    bus = EventBus(ledger)
    first, second = bus.subscribe(), bus.subscribe()

    await bus.append(event())
    await bus.append(event())

    assert [o.record.seq for o in await take(first, 2)] == [1, 2]
    assert [o.record.seq for o in await take(second, 2)] == [1, 2]
    bus.close()


class SignallingBus(EventBus):
    """An `EventBus` that reports when a subscriber starts waiting, so tests need no sleeps."""

    def __init__(self, ledger) -> None:
        super().__init__(ledger)
        self.waiting = asyncio.Event()

    async def wait_beyond(self, seq: int) -> None:
        self.waiting.set()
        await super().wait_beyond(seq)


async def start_waiting(bus: SignallingBus, subscription):
    task = asyncio.create_task(anext(subscription))
    await asyncio.wait_for(bus.waiting.wait(), TIMEOUT)
    return task


async def test_a_waiting_subscriber_wakes_for_a_later_append(ledger):
    bus = SignallingBus(ledger)
    waiter = await start_waiting(bus, bus.subscribe())

    record = await bus.append(event())

    assert (await asyncio.wait_for(waiter, TIMEOUT)).record == record
    bus.close()


async def test_closing_the_bus_ends_waiting_subscriptions(ledger):
    bus = SignallingBus(ledger)
    waiter = await start_waiting(bus, bus.subscribe())

    bus.close()

    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(waiter, TIMEOUT)


async def test_cancelling_a_waiting_subscriber_is_clean(ledger):
    bus = SignallingBus(ledger)
    subscription = bus.subscribe()
    waiter = await start_waiting(bus, subscription)

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    record = await bus.append(event())
    assert (await take(subscription, 1))[0].record == record
    assert not bus._waiters
    bus.close()


async def test_closed_bus_stops_listening_to_the_ledger(ledger):
    bus = EventBus(ledger)
    bus.close()

    ledger.append(event())

    with pytest.raises(StopAsyncIteration):
        await anext(bus.subscribe())


async def test_subscriptions_work_with_async_for(ledger):
    bus = EventBus(ledger)
    for _ in range(3):
        await bus.append(event())
    subscription = bus.subscribe()

    seqs = []
    async for opened in subscription:
        seqs.append(opened.record.seq)
        if len(seqs) == 3:
            break

    assert seqs == [1, 2, 3]
    assert subscription.position == 3
    bus.close()


async def test_closing_twice_is_harmless(ledger):
    bus = EventBus(ledger)
    bus.close()
    bus.close()

    assert bus.closed


async def test_batch_size_must_be_positive(ledger):
    with pytest.raises(ValueError, match="batch_size"):
        EventBus(ledger, batch_size=0)


def test_a_bus_whose_event_loop_ended_stops_listening(ledger, caplog):
    async def create_and_abandon():
        EventBus(ledger)

    asyncio.run(create_and_abandon())

    with caplog.at_level(logging.DEBUG, logger="orvane.kernel.bus"):
        assert ledger.append(event()).seq == 1
        assert ledger.append(event()).seq == 2

    assert [r.getMessage() for r in caplog.records] == ['{"event": "bus.loop_closed"}']


async def test_creating_a_bus_does_not_touch_the_database(ledger):
    ledger.close()

    bus = EventBus(ledger)

    assert not bus.closed
    bus.close()


async def test_creating_and_closing_a_bus_never_waits_for_database_work(ledger):
    with ledger._lock:
        bus = EventBus(ledger)
        bus.close()

    assert bus.closed


async def test_buffered_events_are_never_delivered_after_being_forgotten(ledger):
    for n in range(3):
        ledger.append(event(payload=f"private-{n}"))
    subscription = EventBus(ledger).subscribe()
    first = await take(subscription, 1)

    await asyncio.to_thread(
        ledger.forget_subject, SubjectId("ses_1"), session=SessionId("ses_1"), actor="user"
    )
    rest = await take(subscription, 3)

    assert first[0].content == Revealed(payload="private-0", undo=None)
    assert [o.record.seq for o in rest] == [2, 3, 4]
    assert all(isinstance(o.content, Forgotten) for o in rest[:2])
    assert rest[2].record.event.type == "redaction"


async def test_position_counts_only_delivered_or_skipped_events(ledger):
    for _ in range(3):
        ledger.append(event())
    subscription = EventBus(ledger).subscribe()

    await take(subscription, 1)

    assert subscription.position == 1


async def test_a_subscription_reports_a_closed_ledger(ledger):
    subscription = EventBus(ledger).subscribe()
    ledger.close()

    with pytest.raises(LedgerClosedError):
        await anext(subscription)
