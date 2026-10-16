import asyncio
import logging
from datetime import timedelta

import pytest
from assertions import assert_unchained

from orvane.kernel.bus import EventBus
from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import (
    LedgerStorageError,
    ProjectionFailedError,
    ProjectionsHaltedError,
)
from orvane.kernel.events import NewEvent, OpenedEvent, Revealed, SessionId, SubjectId
from orvane.kernel.projections.rebuild import ProjectionRunner, View
from orvane.kernel.projections.sessions import SessionsProjection, SessionSummary
from orvane.kernel.retention import RetentionKeeper

TIMEOUT = 5


def event(session="ses_1", text="hello", **overrides) -> NewEvent:
    fields = {
        "session": session,
        "actor": "user",
        "type": "chat.message",
        "data_class": DataClass.PERSONAL,
        "payload": {"text": text},
    }
    fields.update(overrides)
    return NewEvent(**fields)


def forget(ledger, session="ses_1"):
    return ledger.forget_subject(SubjectId(session), session=SessionId(session), actor="user")


class TextIndex:
    """A projection that holds plaintext, like a future memory index would."""

    def __init__(self) -> None:
        self.texts: dict[int, str] = {}
        self.applied = 0

    def apply(self, event: OpenedEvent) -> None:
        self.applied += 1
        content = event.content
        if event.record.event.type != "chat.message":
            return
        if isinstance(content, Revealed) and isinstance(content.payload, dict):
            self.texts[event.record.seq] = str(content.payload.get("text"))


class CountingFactory:
    """Builds `TextIndex` instances and counts how many were built."""

    def __init__(self) -> None:
        self.built: list[TextIndex] = []

    def __call__(self) -> TextIndex:
        self.built.append(TextIndex())
        return self.built[-1]


class Signalling(TextIndex):
    """A `TextIndex` that sets `started` on its first apply, so a test can act mid-rebuild."""

    def __init__(self, started: asyncio.Event) -> None:
        super().__init__()
        self.started = started

    def apply(self, event: OpenedEvent) -> None:
        super().apply(event)
        self.started.set()


class SwitchableFactory:
    """Builds plain `TextIndex` instances until `signal_next_build()` is called."""

    def __init__(self) -> None:
        self.started: asyncio.Event | None = None

    def signal_next_build(self) -> asyncio.Event:
        self.started = asyncio.Event()
        return self.started

    def __call__(self) -> TextIndex:
        return TextIndex() if self.started is None else Signalling(self.started)


class Exploding:
    """A projection with a bug: it raises on one sequence number, quoting the event."""

    def __init__(self, at_seq: int) -> None:
        self.at_seq = at_seq

    def apply(self, event: OpenedEvent) -> None:
        if event.record.seq == self.at_seq:
            raise KeyError(f"bug while reading {event.content!r}")


async def test_rebuild_applies_every_event(ledger):
    for text in ["a", "b", "c"]:
        ledger.append(event(text=text))
    index = View(TextIndex)
    runner = ProjectionRunner(ledger, [index])

    await runner.rebuild()

    assert sorted(index.current.texts.values()) == ["a", "b", "c"]
    assert runner.position == 3


async def test_rebuild_crosses_page_boundaries(ledger):
    for n in range(7):
        ledger.append(event(text=str(n)))
    index = View(TextIndex)

    await ProjectionRunner(ledger, [index], page_size=3).rebuild()

    assert len(index.current.texts) == 7


async def test_rebuild_twice_gives_the_same_state(ledger):
    for text in ["a", "b"]:
        ledger.append(event(text=text))
    index = View(TextIndex)
    runner = ProjectionRunner(ledger, [index])

    await runner.rebuild()
    first = dict(index.current.texts)
    await runner.rebuild()

    assert index.current.texts == first


async def test_catch_up_applies_only_new_events(ledger):
    ledger.append(event(text="a"))
    factory = CountingFactory()
    index = View(factory)
    runner = ProjectionRunner(ledger, [index])
    await runner.rebuild()

    ledger.append(event(text="b"))
    await runner.catch_up()

    assert sorted(index.current.texts.values()) == ["a", "b"]
    assert index.current.applied == 2
    assert len(factory.built) == 2


async def test_catch_up_without_a_rebuild_starts_from_the_beginning(ledger):
    ledger.append(event(text="a"))
    index = View(TextIndex)

    await ProjectionRunner(ledger, [index]).catch_up()

    assert list(index.current.texts.values()) == ["a"]


async def test_forgetting_removes_derived_plaintext(ledger):
    ledger.append(event(session="ses_1", text="private"))
    ledger.append(event(session="ses_2", text="kept"))
    index = View(TextIndex)
    runner = ProjectionRunner(ledger, [index])
    await runner.rebuild()

    forget(ledger)
    await runner.catch_up()

    assert list(index.current.texts.values()) == ["kept"]
    assert runner.position == 3


async def test_many_redactions_cost_one_rebuild(ledger):
    for n in range(10):
        ledger.append(event(session=f"ses_{n}"))
    factory = CountingFactory()
    runner = ProjectionRunner(ledger, [View(factory)])
    await runner.rebuild()

    for n in range(10):
        forget(ledger, f"ses_{n}")
    await runner.catch_up()

    filled = [index for index in factory.built if index.applied]
    assert len(filled) == 2
    assert filled[-1].texts == {}
    assert runner.position == 20


async def test_forgotten_plaintext_is_unreadable_while_the_rebuild_runs(ledger):
    for n in range(4):
        ledger.append(event(session="ses_1", text=f"private-{n}"))
    factory = SwitchableFactory()
    index = View(factory)
    runner = ProjectionRunner(ledger, [index], page_size=1)
    await runner.rebuild()
    forget(ledger)
    started = factory.signal_next_build()

    task = asyncio.create_task(runner.catch_up())
    await asyncio.wait_for(started.wait(), TIMEOUT)

    assert index.current.texts == {}
    await asyncio.wait_for(task, TIMEOUT)
    assert index.current.texts == {}


async def test_a_forget_while_catching_up_is_not_missed(ledger):
    ledger.append(event(session="ses_1", text="private"))
    forgotten_once = []

    class ForgetsOnNewEvents(TextIndex):
        def apply(self, event: OpenedEvent) -> None:
            super().apply(event)
            if event.record.seq == 2 and not forgotten_once:
                forgotten_once.append(forget(ledger))

    index = View(ForgetsOnNewEvents)
    runner = ProjectionRunner(ledger, [index])
    await runner.rebuild()
    ledger.append(event(session="ses_1", text="also private"))

    await runner.catch_up()

    assert index.current.texts == {}
    assert runner.position == 3


async def test_a_rebuild_racing_forgets_restarts_until_they_pause(ledger, caplog):
    ledger.append(event(session="ses_0", text="kept"))
    for n in range(1, 4):
        ledger.append(event(session=f"ses_{n}", text=f"private-{n}"))
    pending_forgets = [f"ses_{n}" for n in range(1, 4)]

    class ForgetsDuringBuilds(TextIndex):
        def apply(self, opened: OpenedEvent) -> None:
            super().apply(opened)
            if opened.record.seq == 4 and pending_forgets:
                forget(ledger, pending_forgets.pop(0))

    index = View(ForgetsDuringBuilds)
    runner = ProjectionRunner(ledger, [index], page_size=1)

    with caplog.at_level(logging.INFO, logger="orvane.kernel.projections.rebuild"):
        await runner.rebuild()

    assert list(index.current.texts.values()) == ["kept"]
    assert runner.position == 7
    # Filter by logger: under the full suite caplog can also see sibling INFO lines
    # (e.g. ledger.redaction) even when at_level targets the rebuild logger.
    restarts = [
        r.getMessage() for r in caplog.records if r.name == "orvane.kernel.projections.rebuild"
    ]
    assert restarts == ['{"event": "projection.rebuild_restarted"}'] * 3


async def test_waiters_are_released_when_following_stops(ledger):
    bus = EventBus(ledger)
    runner = ProjectionRunner(ledger, [View(TextIndex)])
    follower = runner.start_following(bus)
    waiter = asyncio.create_task(runner.wait_until_applied(1))

    bus.close()
    await asyncio.wait_for(follower, TIMEOUT)

    with pytest.raises(ProjectionsHaltedError):
        await asyncio.wait_for(waiter, TIMEOUT)


async def test_waiters_are_released_when_a_projection_fails(ledger):
    bus = EventBus(ledger)
    runner = ProjectionRunner(ledger, [View(lambda: Exploding(at_seq=1))])
    follower = runner.start_following(bus)
    waiter = asyncio.create_task(runner.wait_until_applied(1))

    await bus.append(event())

    with pytest.raises(ProjectionsHaltedError):
        await asyncio.wait_for(waiter, TIMEOUT)
    with pytest.raises(ProjectionFailedError):
        await asyncio.wait_for(follower, TIMEOUT)
    bus.close()


async def test_a_failed_standalone_rebuild_does_not_halt_a_running_follow(ledger):
    armed = [False]

    class FailsWhenArmed(TextIndex):
        def apply(self, opened: OpenedEvent) -> None:
            if armed[0]:
                armed[0] = False
                raise RuntimeError("transient bug")
            super().apply(opened)

    ledger.append(event(text="a"))
    bus = EventBus(ledger)
    index = View(FailsWhenArmed)
    runner = ProjectionRunner(ledger, [index])
    follower = runner.start_following(bus)
    await asyncio.wait_for(runner.wait_until_applied(1), TIMEOUT)

    armed[0] = True
    with pytest.raises(ProjectionFailedError):
        await runner.rebuild()
    record = await bus.append(event(text="b"))

    await asyncio.wait_for(runner.wait_until_applied(record.seq), TIMEOUT)
    assert sorted(index.current.texts.values()) == ["a", "b"]
    bus.close()
    await asyncio.wait_for(follower, TIMEOUT)


async def test_the_follower_refills_views_cleared_by_a_failed_rebuild_without_new_commits(ledger):
    armed = [False]

    class FailsWhenArmed(TextIndex):
        def apply(self, opened: OpenedEvent) -> None:
            if armed[0]:
                armed[0] = False
                raise RuntimeError("transient bug")
            super().apply(opened)

    ledger.append(event(text="a"))
    bus = EventBus(ledger)
    index = View(FailsWhenArmed)
    runner = ProjectionRunner(ledger, [index])
    follower = runner.start_following(bus)
    await asyncio.wait_for(runner.wait_until_applied(1), TIMEOUT)

    armed[0] = True
    with pytest.raises(ProjectionFailedError):
        await runner.rebuild()

    await asyncio.wait_for(runner.wait_until_applied(1), TIMEOUT)
    assert list(index.current.texts.values()) == ["a"]
    bus.close()
    await asyncio.wait_for(follower, TIMEOUT)


async def test_the_follower_refills_views_cleared_by_a_cancelled_rebuild(ledger):
    for n in range(4):
        ledger.append(event(text=str(n)))
    bus = EventBus(ledger)
    factory = SwitchableFactory()
    index = View(factory)
    runner = ProjectionRunner(ledger, [index], page_size=1)
    follower = runner.start_following(bus)
    await asyncio.wait_for(runner.wait_until_applied(4), TIMEOUT)
    started = factory.signal_next_build()

    rebuild = asyncio.create_task(runner.rebuild())
    await asyncio.wait_for(started.wait(), TIMEOUT)
    rebuild.cancel()
    with pytest.raises(asyncio.CancelledError):
        await rebuild

    await asyncio.wait_for(runner.wait_until_applied(4), TIMEOUT)
    assert len(index.current.texts) == 4
    bus.close()
    await asyncio.wait_for(follower, TIMEOUT)


def test_a_follower_that_cannot_start_is_not_counted(ledger):
    async def make_bus():
        return EventBus(ledger)

    bus = asyncio.run(make_bus())
    runner = ProjectionRunner(ledger, [View(TextIndex)])

    with pytest.raises(RuntimeError):
        runner.start_following(bus)
    with pytest.raises(ProjectionsHaltedError):
        asyncio.run(runner.wait_until_applied(1))


async def test_a_rebuild_survives_a_refused_retention_write(ledger, monkeypatch, caplog):
    ledger.append(event(text="a"))

    def refuse() -> None:
        raise LedgerStorageError("database is locked")

    monkeypatch.setattr(ledger, "enforce_retention", refuse)
    index = View(TextIndex)

    with caplog.at_level(logging.WARNING, logger="orvane.kernel.projections.rebuild"):
        await ProjectionRunner(ledger, [index]).rebuild()

    assert list(index.current.texts.values()) == ["a"]
    assert [r.getMessage() for r in caplog.records] == ['{"event": "projection.retention_skipped"}']


async def test_waits_continue_while_any_follower_remains(ledger):
    first_bus, second_bus = EventBus(ledger), EventBus(ledger)
    runner = ProjectionRunner(ledger, [View(TextIndex)])
    first = runner.start_following(first_bus)
    second = runner.start_following(second_bus)
    await asyncio.wait_for(runner.wait_until_applied(0), TIMEOUT)

    first_bus.close()
    await asyncio.wait_for(first, TIMEOUT)
    record = await second_bus.append(event())

    await asyncio.wait_for(runner.wait_until_applied(record.seq), TIMEOUT)
    second_bus.close()
    await asyncio.wait_for(second, TIMEOUT)


async def test_waiting_without_a_follower_fails_at_once(ledger):
    runner = ProjectionRunner(ledger, [View(TextIndex)])

    with pytest.raises(ProjectionsHaltedError):
        await runner.wait_until_applied(1)


async def test_a_forget_by_another_ledger_instance_is_applied_from_its_redaction(open_ledger):
    ledger = open_ledger()
    other_process = open_ledger()
    ledger.append(event(session="ses_1", text="private"))
    ledger.append(event(session="ses_2", text="kept"))
    index = View(TextIndex)
    runner = ProjectionRunner(ledger, [index])
    await runner.rebuild()

    forget(other_process)
    ledger.append(event(session="ses_2", text="later"))
    await runner.catch_up()

    assert sorted(index.current.texts.values()) == ["kept", "later"]
    assert index.current.applied == 4
    assert runner.position == 4


async def test_waiting_for_an_applied_position_returns_at_once(ledger):
    ledger.append(event())
    runner = ProjectionRunner(ledger, [View(TextIndex)])
    await runner.rebuild()

    await asyncio.wait_for(runner.wait_until_applied(1), TIMEOUT)


def test_a_view_belongs_to_one_runner(ledger):
    index = View(TextIndex)
    ProjectionRunner(ledger, [index])

    with pytest.raises(ValueError, match="one runner"):
        ProjectionRunner(ledger, [index])


def test_a_view_cannot_be_given_twice_and_a_rejected_runner_claims_nothing(ledger):
    index, other = View(TextIndex), View(TextIndex)

    with pytest.raises(ValueError, match="one runner"):
        ProjectionRunner(ledger, [index, other, index])

    assert not index.claimed
    assert not other.claimed
    ProjectionRunner(ledger, [other])
    assert other.claimed


async def test_readers_see_the_previous_state_until_a_rebuild_completes(ledger):
    for n in range(6):
        ledger.append(event(text=str(n)))
    factory = SwitchableFactory()
    index = View(factory)
    runner = ProjectionRunner(ledger, [index], page_size=1)
    await runner.rebuild()
    before = index.current
    started = factory.signal_next_build()

    task = asyncio.create_task(runner.rebuild())
    await asyncio.wait_for(started.wait(), TIMEOUT)

    assert index.current is before
    assert len(index.current.texts) == 6
    await asyncio.wait_for(task, TIMEOUT)
    assert isinstance(index.current, Signalling)
    assert len(index.current.texts) == 6


async def test_a_forget_during_a_rebuild_is_never_missed(ledger):
    ledger.append(event(session="ses_1", text="private"))
    ledger.append(event(session="ses_2", text="kept"))
    forgotten_once = []

    class ForgetsMidway(TextIndex):
        def apply(self, event: OpenedEvent) -> None:
            super().apply(event)
            if not forgotten_once:
                forgotten_once.append(forget(ledger))

    index = View(ForgetsMidway)

    await ProjectionRunner(ledger, [index], page_size=1).rebuild()

    assert list(index.current.texts.values()) == ["kept"]


async def test_a_failing_projection_clears_every_view(ledger):
    for n in range(3):
        ledger.append(event(text=f"secret-{n}"))
    first, second = View(TextIndex), View(TextIndex)
    runner = ProjectionRunner(ledger, [first, View(lambda: Exploding(at_seq=4)), second])
    await runner.rebuild()

    ledger.append(event(text="secret-3"))
    with pytest.raises(ProjectionFailedError) as caught:
        await runner.catch_up()

    assert caught.value.seq == 4
    assert caught.value.projection == "Exploding"
    assert_unchained(caught.value, "secret")
    assert first.current.texts == second.current.texts == {}
    assert runner.position == 0


async def test_a_failing_rebuild_clears_every_view(ledger):
    ledger.append(event(text="a"))
    index = View(TextIndex)
    runner = ProjectionRunner(ledger, [index, View(lambda: Exploding(at_seq=2))])
    await runner.rebuild()
    ledger.append(event(text="b"))

    with pytest.raises(ProjectionFailedError):
        await runner.rebuild()

    assert index.current.texts == {}
    assert runner.position == 0


async def test_a_cancelled_rebuild_clears_every_view(ledger):
    for n in range(4):
        ledger.append(event(text=str(n)))
    factory = SwitchableFactory()
    index = View(factory)
    runner = ProjectionRunner(ledger, [index], page_size=1)
    await runner.rebuild()
    started = factory.signal_next_build()

    task = asyncio.create_task(runner.rebuild())
    await asyncio.wait_for(started.wait(), TIMEOUT)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert index.current.texts == {}
    assert runner.position == 0


async def test_expiry_reaches_projections_through_the_retention_keeper(ledger, clock):
    ledger.append(event(text="short-lived", data_class=DataClass.SENSITIVE))
    index = View(TextIndex)
    runner = ProjectionRunner(ledger, [index])
    await runner.rebuild()

    clock.advance(timedelta(days=7))
    await RetentionKeeper(ledger).enforce()
    await runner.catch_up()

    assert index.current.texts == {}


async def test_following_the_bus_keeps_projections_current(ledger):
    bus = EventBus(ledger)
    index = View(TextIndex)
    runner = ProjectionRunner(ledger, [index])
    follower = runner.start_following(bus)

    record = await bus.append(event(text="live"))
    await asyncio.wait_for(runner.wait_until_applied(record.seq), TIMEOUT)
    assert list(index.current.texts.values()) == ["live"]

    receipt = await asyncio.to_thread(forget, ledger)
    await asyncio.wait_for(runner.wait_until_applied(receipt.record.seq), TIMEOUT)
    assert index.current.texts == {}

    bus.close()
    await asyncio.wait_for(follower, TIMEOUT)


async def test_rebuilding_while_following_never_applies_an_event_twice(ledger):
    bus = EventBus(ledger)
    factory = CountingFactory()
    runner = ProjectionRunner(ledger, [View(factory)])
    follower = runner.start_following(bus)

    for _ in range(3):
        await bus.append(event())
    await runner.rebuild()
    await asyncio.wait_for(runner.wait_until_applied(3), TIMEOUT)
    await runner.catch_up()

    assert factory.built[-1].applied == 3
    bus.close()
    await asyncio.wait_for(follower, TIMEOUT)


def test_page_size_must_be_positive(ledger):
    with pytest.raises(ValueError, match="page_size"):
        ProjectionRunner(ledger, [], page_size=0)


async def test_rebuild_after_forgetting_spans_pages(ledger):
    for n in range(5):
        ledger.append(event(session="ses_1", text=str(n)))
    forget(ledger)
    for n in range(4):
        ledger.append(event(session="ses_2", text=f"after-{n}"))
    index = View(TextIndex)

    await ProjectionRunner(ledger, [index], page_size=2).rebuild()

    assert sorted(index.current.texts.values()) == [f"after-{n}" for n in range(4)]


async def test_sessions_projection_summarizes_activity(ledger, clock):
    ledger.append(event(session="ses_a"))
    clock.advance(timedelta(minutes=5))
    ledger.append(event(session="ses_b"))
    clock.advance(timedelta(minutes=5))
    last = ledger.append(event(session="ses_a"))
    sessions = View(SessionsProjection)

    await ProjectionRunner(ledger, [sessions]).rebuild()

    first_ts = last.event.ts_us - 10 * 60 * 1_000_000
    assert sessions.current.summaries() == [
        SessionSummary(
            session=SessionId("ses_a"),
            first_ts_us=first_ts,
            last_ts_us=last.event.ts_us,
            events=2,
            forgotten=0,
        ),
        SessionSummary(
            session=SessionId("ses_b"),
            first_ts_us=first_ts + 5 * 60 * 1_000_000,
            last_ts_us=first_ts + 5 * 60 * 1_000_000,
            events=1,
            forgotten=0,
        ),
    ]
    assert sessions.current.get(SessionId("ses_b")).events == 1
    assert sessions.current.get(SessionId("missing")) is None


async def test_sessions_projection_counts_forgotten_events(ledger):
    ledger.append(event(session="ses_a"))
    ledger.append(event(session="ses_a"))
    forget(ledger, "ses_a")
    sessions = View(SessionsProjection)

    await ProjectionRunner(ledger, [sessions]).rebuild()

    summary = sessions.current.get(SessionId("ses_a"))
    assert summary.events == 3
    assert summary.forgotten == 2
