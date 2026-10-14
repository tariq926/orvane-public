import pytest
from pydantic import ValidationError

from orvane.kernel.bus import EventBus
from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import (
    EventDraft,
    EventId,
    KeyId,
    LedgerRecord,
    NewEvent,
    SealedEvent,
    SessionId,
)
from orvane.kernel.writer import EventSink, EventWriter


class RecordingSink:
    """Remembers every event offered to it and answers with one fixed record."""

    def __init__(self) -> None:
        self.events: list[NewEvent] = []
        self.record = LedgerRecord(
            seq=1,
            event=SealedEvent(
                id=EventId("evt_" + "1" * 32),
                ts_us=0,
                session=SessionId("ses_1"),
                actor="user",
                type="chat.message",
                data_class=DataClass.PERSONAL,
                key_id=KeyId("key_" + "1" * 32),
                payload_ct=b"",
                undo_ct=None,
                meta={},
                caused_by=None,
                taint=(),
            ),
            prev_hash="0" * 64,
            hash="1" * 64,
        )

    async def append(self, event: NewEvent) -> LedgerRecord:
        self.events.append(event)
        return self.record


def draft(**overrides: object) -> EventDraft:
    fields: dict[str, object] = {
        "session": "ses_1",
        "type": "chat.message",
        "data_class": DataClass.PERSONAL,
        "payload": {"text": "hi"},
    }
    fields.update(overrides)
    return EventDraft.model_validate(fields)


async def test_writer_stamps_its_actor_on_every_event():
    sink = RecordingSink()
    writer = EventWriter(sink, actor="skill:notes")

    await writer.append(draft())
    await writer.append(draft(payload=2))

    assert [e.actor for e in sink.events] == ["skill:notes", "skill:notes"]
    assert writer.actor == "skill:notes"


async def test_writer_preserves_every_other_field():
    sink = RecordingSink()
    original = draft(
        meta={"n": 1},
        caused_by="evt_" + "0" * 32,
        taint=frozenset({"untrusted:web"}),
        undo={"op": "restore"},
        subject="mem_1",
    )

    await EventWriter(sink, actor="user").append(original)

    (event,) = sink.events
    assert event.model_dump(exclude={"actor"}) == original.model_dump()


async def test_writer_appends_exactly_once_and_returns_the_sink_record():
    sink = RecordingSink()

    record = await EventWriter(sink, actor="system").append(draft())

    assert record is sink.record
    assert len(sink.events) == 1


def test_draft_has_no_actor_field():
    assert "actor" not in EventDraft.model_fields
    with pytest.raises(ValidationError):
        draft(actor="user")


@pytest.mark.parametrize("actor", ["", "root", "model:", "Skill:x", "user ", "agent:mcp:"])
def test_writer_refuses_invalid_actors_when_created(actor):
    with pytest.raises(ValueError, match="not a valid actor"):
        EventWriter(RecordingSink(), actor=actor)


def test_invalid_actor_error_is_not_chained():
    with pytest.raises(ValueError, match="not a valid actor") as caught:
        EventWriter(RecordingSink(), actor="root")
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_attributed_to_refuses_invalid_actors():
    with pytest.raises(ValidationError):
        draft().attributed_to("root")


def test_attributed_to_builds_an_equal_event():
    built = draft().attributed_to("user")
    assert built == NewEvent(
        session="ses_1",
        actor="user",
        type="chat.message",
        data_class=DataClass.PERSONAL,
        payload={"text": "hi"},
    )


async def test_event_bus_is_an_event_sink(ledger):
    bus = EventBus(ledger)
    sink: EventSink = bus
    writer = EventWriter(sink, actor="channel:telegram")

    record = await writer.append(draft())

    assert record.event.actor == "channel:telegram"
    bus.close()
