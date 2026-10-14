import sqlite3
from datetime import timedelta

import pytest

from orvane.kernel.crypto import SecretKey
from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import (
    InvalidEventError,
    LedgerClosedError,
    LedgerCorruptError,
    LedgerTamperedError,
    MasterKeyMismatchError,
    ReservedEventTypeError,
    SecretDataRefusedError,
    UnknownEventError,
    UnsupportedSchemaError,
)
from orvane.kernel.events import EventId, NewEvent, Revealed, SessionId, new_event_id
from orvane.kernel.hashchain import GENESIS_HASH


def event(**overrides) -> NewEvent:
    fields = {
        "session": "ses_1",
        "actor": "user",
        "type": "chat.message",
        "data_class": DataClass.PERSONAL,
        "payload": {"text": "make a folder"},
    }
    fields.update(overrides)
    return NewEvent(**fields)


def test_append_returns_the_first_linked_record(ledger, clock):
    record = ledger.append(event())

    assert record.seq == 1
    assert record.prev_hash == GENESIS_HASH
    assert record.event.ts_us == int(clock.now().timestamp()) * 1_000_000
    assert record.event.id.startswith("evt_")


def test_appends_chain_onto_each_other(ledger):
    first = ledger.append(event())
    second = ledger.append(event())

    assert second.seq == 2
    assert second.prev_hash == first.hash


def test_payload_and_undo_read_back_exactly(ledger):
    record = ledger.append(
        event(payload={"tool": "files.move", "args": [1, 2.5, None]}, undo={"tool": "files.move"})
    )

    opened = ledger.get(record.event.id)

    assert opened.record == record
    assert opened.content == Revealed(
        payload={"tool": "files.move", "args": [1, 2.5, None]}, undo={"tool": "files.move"}
    )


def test_metadata_and_provenance_are_stored(ledger):
    parent = ledger.append(event())
    child = ledger.append(
        event(
            actor="skill:files",
            type="action.executed",
            meta={"tool": "files.move", "risk": 1, "reversibility": "R0"},
            caused_by=parent.event.id,
            taint={"untrusted:web", "untrusted:email"},
        )
    )

    stored = ledger.get(child.event.id).record.event

    assert stored.meta == {"tool": "files.move", "risk": 1, "reversibility": "R0"}
    assert stored.caused_by == parent.event.id
    assert stored.taint == ("untrusted:email", "untrusted:web")
    assert stored.actor == "skill:files"


def test_unknown_event_id_is_an_error(ledger):
    with pytest.raises(UnknownEventError):
        ledger.get(new_event_id())


def test_iteration_is_in_sequence_order_and_filters_by_session(ledger):
    for session in ["ses_a", "ses_b", "ses_a", "ses_c", "ses_a"]:
        ledger.append(event(session=session))

    all_seqs = [opened.record.seq for opened in ledger.iter_events()]
    session_a = [opened.record.seq for opened in ledger.iter_events(session=SessionId("ses_a"))]
    after_two = [opened.record.seq for opened in ledger.iter_events(after_seq=2)]

    assert all_seqs == [1, 2, 3, 4, 5]
    assert session_a == [1, 3, 5]
    assert after_two == [3, 4, 5]


def test_iteration_crosses_page_boundaries(ledger):
    for _ in range(ledger.PAGE_SIZE + 3):
        ledger.append(event(data_class=DataClass.PUBLIC, payload=None))

    assert sum(1 for _ in ledger.iter_events()) == ledger.PAGE_SIZE + 3
    assert ledger.verify().events_checked == ledger.PAGE_SIZE + 3


def test_secret_data_is_refused_before_anything_is_written(ledger):
    with pytest.raises(SecretDataRefusedError):
        ledger.append(event(data_class=DataClass.SECRET))

    assert ledger.verify().events_checked == 0


def test_callers_cannot_forge_redaction_events(ledger):
    with pytest.raises(ReservedEventTypeError):
        ledger.append(event(type="redaction"))


def test_oversized_payload_is_rejected(ledger):
    with pytest.raises(InvalidEventError, match="payload"):
        ledger.append(event(payload="x" * (ledger.MAX_PAYLOAD_BYTES + 1)))


def test_oversized_meta_is_rejected(ledger):
    with pytest.raises(InvalidEventError, match="meta"):
        ledger.append(event(meta={"blob": "x" * ledger.MAX_META_BYTES}))


def test_non_finite_float_is_rejected_without_writing(ledger):
    with pytest.raises(InvalidEventError):
        ledger.append(event(payload={"x": float("nan")}))

    assert ledger.verify().events_checked == 0


def test_verify_reports_the_head(ledger):
    ledger.append(event())
    last = ledger.append(event())

    report = ledger.verify()

    assert report.events_checked == 2
    assert report.head_hash == last.hash


def test_events_survive_reopening(open_ledger):
    first = open_ledger()
    record = first.append(event())
    first.close()

    reopened = open_ledger()

    assert reopened.get(record.event.id).content.payload == {"text": "make a folder"}
    assert reopened.append(event()).prev_hash == record.hash


def test_a_different_master_key_is_refused_at_open(open_ledger, master_keys):
    first = open_ledger()
    first.append(event())
    first.close()
    master_keys.key = SecretKey.generate()

    with pytest.raises(MasterKeyMismatchError):
        open_ledger()


def test_a_corrupted_wrapped_key_is_corruption(ledger, ledger_path):
    record = ledger.append(event())
    raw = sqlite3.connect(ledger_path)
    try:
        raw.execute("UPDATE subject_keys SET wrapped = zeroblob(60)")
        raw.commit()
    finally:
        raw.close()

    with pytest.raises(LedgerCorruptError):
        ledger.get(record.event.id)


def test_tampering_through_a_raw_connection_is_detected_by_verify(ledger, ledger_path):
    ledger.append(event())
    ledger.append(event())
    raw = sqlite3.connect(ledger_path)
    try:
        raw.execute("DROP TRIGGER events_no_update")
        raw.execute("UPDATE events SET meta = '{\"forged\":true}' WHERE seq = 1")
        raw.commit()
    finally:
        raw.close()

    with pytest.raises(LedgerTamperedError) as caught:
        ledger.verify()

    assert caught.value.seq == 1


def test_swapped_ciphertext_fails_authentication(ledger, ledger_path):
    first = ledger.append(event(payload="first"))
    ledger.append(event(payload="second"))
    raw = sqlite3.connect(ledger_path)
    try:
        raw.execute("DROP TRIGGER events_no_update")
        raw.execute(
            "UPDATE events SET payload_ct = (SELECT payload_ct FROM events WHERE seq = 2) "
            "WHERE seq = 1"
        )
        raw.commit()
    finally:
        raw.close()

    with pytest.raises(LedgerCorruptError):
        ledger.get(first.event.id)


@pytest.mark.parametrize(
    "damage",
    [
        "UPDATE events SET meta = 'not json' WHERE seq = 1",
        "UPDATE events SET meta = '[1,2]' WHERE seq = 1",
        "UPDATE events SET taint = '{}' WHERE seq = 1",
        "UPDATE events SET data_class = 'classified' WHERE seq = 1",
    ],
)
def test_damaged_rows_are_reported_as_corruption(ledger, ledger_path, damage):
    record = ledger.append(event())
    raw = sqlite3.connect(ledger_path)
    try:
        raw.execute("DROP TRIGGER events_no_update")
        raw.execute(damage)
        raw.commit()
    finally:
        raw.close()

    with pytest.raises(LedgerCorruptError):
        ledger.get(record.event.id)
    with pytest.raises(LedgerCorruptError):
        ledger.verify()


def test_reading_an_event_whose_key_vanished_without_shredding_is_corruption(ledger, ledger_path):
    record = ledger.append(event())
    raw = sqlite3.connect(ledger_path)
    try:
        raw.execute("DELETE FROM subject_keys")
        raw.commit()
    finally:
        raw.close()

    with pytest.raises(LedgerCorruptError):
        ledger.get(record.event.id)


def test_newer_schema_is_refused(open_ledger, ledger_path):
    open_ledger().close()
    raw = sqlite3.connect(ledger_path)
    try:
        raw.execute("PRAGMA user_version = 99")
    finally:
        raw.close()

    with pytest.raises(UnsupportedSchemaError):
        open_ledger()


def test_closed_ledger_refuses_work(ledger):
    ledger.close()

    with pytest.raises(LedgerClosedError):
        ledger.append(event())
    ledger.close()


def test_ledger_is_a_context_manager(open_ledger):
    with open_ledger() as ledger:
        ledger.append(event())

    with pytest.raises(LedgerClosedError):
        ledger.verify()


def test_key_rotates_after_the_rotation_period(ledger, clock):
    first = ledger.append(event())
    same_day = ledger.append(event())
    clock.advance(timedelta(days=1))
    next_day = ledger.append(event())

    assert first.event.key_id == same_day.event.key_id
    assert next_day.event.key_id != first.event.key_id


def test_each_subject_and_data_class_gets_its_own_key(ledger):
    personal = ledger.append(event())
    sensitive = ledger.append(event(data_class=DataClass.SENSITIVE))
    other_subject = ledger.append(event(subject="contact_7"))

    assert len({personal.event.key_id, sensitive.event.key_id, other_subject.event.key_id}) == 3


def test_master_key_is_loaded_once_per_open(ledger, master_keys):
    ledger.append(event())
    ledger.get(ledger.append(event()).event.id)

    assert master_keys.loads == 1


def test_event_ids_must_be_well_formed_to_be_looked_up(ledger):
    with pytest.raises(UnknownEventError):
        ledger.get(EventId("evt_missing"))
