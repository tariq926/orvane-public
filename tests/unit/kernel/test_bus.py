import asyncio
import threading
from datetime import timedelta

import pytest

from orvane.kernel.bus import EventBus
from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import NewEvent, SessionId, SubjectId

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


async def test_a_waiting_subscriber_wakes_for_a_later_append(ledger):
    bus = EventBus(ledger)
    subscription = bus.subscribe()
    waiter = asyncio.create_task(take(subscription, 1))
    await asyncio.sleep(0)

    record = await bus.append(event())

    assert (await waiter)[0].record == record
    bus.close()


async def test_closing_the_bus_ends_waiting_subscriptions(ledger):
    bus = EventBus(ledger)
    subscription = bus.subscribe()
    waiter = asyncio.create_task(anext(subscription))
    await asyncio.sleep(0.01)

    bus.close()

    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(waiter, TIMEOUT)


async def test_cancelling_a_waiting_subscriber_is_clean(ledger):
    bus = EventBus(ledger)
    subscription = bus.subscribe()
    waiter = asyncio.create_task(anext(subscription))
    await asyncio.sleep(0.01)

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    record = await bus.append(event())
    assert (await take(subscription, 1))[0].record == record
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


def test_a_bus_whose_event_loop_ended_does_not_break_appends(ledger):
    async def create_and_abandon():
        EventBus(ledger)

    asyncio.run(create_and_abandon())

    assert ledger.append(event()).seq == 1


async def test_head_is_known_at_creation(ledger):
    ledger.append(event())
    ledger.append(event())

    bus = EventBus(ledger)

    assert bus.head_seq == 2
    bus.close()
