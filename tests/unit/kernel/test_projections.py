import asyncio
from datetime import timedelta

import pytest

from orvane.kernel.bus import EventBus
from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import NewEvent, OpenedEvent, Revealed, SessionId, SubjectId
from orvane.kernel.projections.rebuild import ProjectionRunner
from orvane.kernel.projections.sessions import SessionsProjection, SessionSummary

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


class TextIndex:
    """A projection that holds plaintext, like a future memory index would."""

    def __init__(self) -> None:
        self.texts: dict[str, str] = {}
        self.resets = 0
        self.changed = asyncio.Event()

    def reset(self) -> None:
        self.texts = {}
        self.resets += 1

    def apply(self, event: OpenedEvent) -> None:
        self.changed.set()
        content = event.content
        if event.record.event.type != "chat.message":
            return
        if isinstance(content, Revealed) and isinstance(content.payload, dict):
            self.texts[event.record.event.id] = str(content.payload.get("text"))


async def test_rebuild_applies_every_event(ledger):
    for text in ["a", "b", "c"]:
        ledger.append(event(text=text))
    index = TextIndex()
    runner = ProjectionRunner(ledger, [index])

    await runner.rebuild()

    assert sorted(index.texts.values()) == ["a", "b", "c"]
    assert runner.position == 3


async def test_rebuild_crosses_page_boundaries(ledger):
    for n in range(7):
        ledger.append(event(text=str(n)))
    index = TextIndex()

    await ProjectionRunner(ledger, [index], page_size=3).rebuild()

    assert len(index.texts) == 7


async def test_rebuild_twice_gives_the_same_state(ledger):
    for text in ["a", "b"]:
        ledger.append(event(text=text))
    index = TextIndex()
    runner = ProjectionRunner(ledger, [index])

    await runner.rebuild()
    first = dict(index.texts)
    await runner.rebuild()

    assert index.texts == first


async def test_catch_up_applies_only_new_events(ledger):
    ledger.append(event(text="a"))
    index = TextIndex()
    runner = ProjectionRunner(ledger, [index])
    await runner.rebuild()

    ledger.append(event(text="b"))
    applied = await runner.catch_up()

    assert applied == 1
    assert sorted(index.texts.values()) == ["a", "b"]
    assert index.resets == 1


async def test_forgetting_removes_derived_plaintext(ledger):
    ledger.append(event(session="ses_1", text="private"))
    ledger.append(event(session="ses_2", text="kept"))
    index = TextIndex()
    runner = ProjectionRunner(ledger, [index])
    await runner.rebuild()

    ledger.forget_subject(SubjectId("ses_1"), session=SessionId("ses_1"), actor="user")
    await runner.catch_up()

    assert list(index.texts.values()) == ["kept"]
    assert runner.position == 3


async def test_expiry_removes_derived_plaintext(ledger, clock):
    ledger.append(event(text="short-lived", data_class=DataClass.SENSITIVE))
    index = TextIndex()
    runner = ProjectionRunner(ledger, [index])
    await runner.rebuild()

    clock.advance(timedelta(days=7))
    ledger.enforce_retention()
    await runner.catch_up()

    assert index.texts == {}


async def test_following_the_bus_keeps_projections_current(ledger):
    bus = EventBus(ledger)
    index = TextIndex()
    runner = ProjectionRunner(ledger, [index])
    await runner.rebuild()
    follower = asyncio.create_task(runner.follow(bus))

    await bus.append(event(text="live"))
    await asyncio.wait_for(_until(index, lambda: "live" in index.texts.values()), TIMEOUT)
    await asyncio.to_thread(
        ledger.forget_subject, SubjectId("ses_1"), session=SessionId("ses_1"), actor="user"
    )
    await asyncio.wait_for(_until(index, lambda: runner.position == 2), TIMEOUT)

    assert index.texts == {}

    bus.close()
    await asyncio.wait_for(follower, TIMEOUT)
    assert runner.position == 2


def test_page_size_must_be_positive(ledger):
    with pytest.raises(ValueError, match="page_size"):
        ProjectionRunner(ledger, [], page_size=0)


async def test_forgetting_during_a_multi_page_rebuild_stops_at_the_redaction(ledger):
    for n in range(5):
        ledger.append(event(session="ses_1", text=str(n)))
    ledger.forget_subject(SubjectId("ses_1"), session=SessionId("ses_1"), actor="user")
    for n in range(4):
        ledger.append(event(session="ses_2", text=f"after-{n}"))
    index = TextIndex()

    await ProjectionRunner(ledger, [index], page_size=2).rebuild()

    assert sorted(index.texts.values()) == [f"after-{n}" for n in range(4)]


async def test_sessions_projection_summarizes_activity(ledger, clock):
    ledger.append(event(session="ses_a"))
    clock.advance(timedelta(minutes=5))
    ledger.append(event(session="ses_b"))
    clock.advance(timedelta(minutes=5))
    last = ledger.append(event(session="ses_a"))
    sessions = SessionsProjection()

    await ProjectionRunner(ledger, [sessions]).rebuild()

    first_ts = last.event.ts_us - 10 * 60 * 1_000_000
    assert sessions.summaries() == [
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
    assert sessions.get(SessionId("ses_b")).events == 1
    assert sessions.get(SessionId("missing")) is None


async def test_sessions_projection_counts_forgotten_events(ledger):
    ledger.append(event(session="ses_a"))
    ledger.append(event(session="ses_a"))
    ledger.forget_subject(SubjectId("ses_a"), session=SessionId("ses_a"), actor="user")
    sessions = SessionsProjection()

    await ProjectionRunner(ledger, [sessions]).rebuild()

    summary = sessions.get(SessionId("ses_a"))
    assert summary.events == 3
    assert summary.forgotten == 2


async def _until(index, condition):
    while not condition():
        index.changed.clear()
        await index.changed.wait()
