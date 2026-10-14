from datetime import timedelta

import pytest

from orvane.kernel.data_classes import DataClass, RetentionPolicy
from orvane.kernel.errors import ReservedSubjectError
from orvane.kernel.events import (
    ForgetReason,
    Forgotten,
    NewEvent,
    Revealed,
    SessionId,
    SubjectId,
)
from orvane.kernel.shred import SYSTEM_SESSION


def event(**overrides) -> NewEvent:
    fields = {
        "session": "ses_1",
        "actor": "user",
        "type": "chat.message",
        "data_class": DataClass.PERSONAL,
        "payload": {"text": "my private note"},
    }
    fields.update(overrides)
    return NewEvent(**fields)


def forget(ledger, subject="ses_1"):
    return ledger.forget_subject(SubjectId(subject), session=SessionId("ses_9"), actor="user")


def test_forgetting_a_subject_hides_its_payloads(ledger):
    record = ledger.append(event())

    forget(ledger)

    assert ledger.get(record.event.id).content == Forgotten(ForgetReason.SHREDDED)


def test_forgetting_leaves_other_subjects_readable(ledger):
    kept = ledger.append(event(session="ses_2"))
    ledger.append(event())

    forget(ledger)

    assert isinstance(ledger.get(kept.event.id).content, Revealed)


def test_forgetting_covers_every_data_class_and_rotated_key(ledger, clock):
    records = [ledger.append(event()), ledger.append(event(data_class=DataClass.SENSITIVE))]
    clock.advance(timedelta(days=2))
    records.append(ledger.append(event()))

    receipt = forget(ledger)

    assert len(receipt.key_ids) == 3
    assert all(isinstance(ledger.get(r.event.id).content, Forgotten) for r in records)


def test_redaction_event_records_that_not_what(ledger):
    ledger.append(event(subject="contact_alice", data_class=DataClass.SENSITIVE))

    receipt = forget(ledger, subject="contact_alice")

    assert receipt.record is not None
    redaction = ledger.get(receipt.record.event.id)
    assert redaction.record.event.type == "redaction"
    assert redaction.record.event.data_class is DataClass.PUBLIC
    assert redaction.record.event.session == "ses_9"
    assert redaction.record.event.actor == "user"
    assert redaction.record.event.meta == {
        "scope": "subject",
        "categories": ["sensitive"],
        "keys_shredded": 1,
        "key_ids": list(receipt.key_ids),
    }
    assert "alice" not in str(redaction)


def test_chain_still_verifies_after_forgetting(ledger):
    ledger.append(event())
    ledger.append(event(session="ses_2"))

    forget(ledger)

    assert ledger.verify().events_checked == 3


def test_forgetting_an_unknown_subject_is_a_quiet_no_op(ledger):
    receipt = forget(ledger, subject="nobody")

    assert receipt.key_ids == ()
    assert receipt.record is None
    assert receipt.residue_cleared
    assert ledger.verify().events_checked == 0


def test_forgetting_reports_that_the_write_ahead_log_was_cleared(ledger):
    ledger.append(event())

    assert forget(ledger).residue_cleared


def test_the_kernel_subject_cannot_be_forgotten(ledger):
    ledger.append(event())
    forget(ledger)

    with pytest.raises(ReservedSubjectError):
        forget(ledger, subject="orvane.ledger")

    assert ledger.verify().events_checked == 2


def test_forgotten_subject_gets_a_fresh_key_for_new_events(ledger):
    old = ledger.append(event())
    forget(ledger)

    new = ledger.append(event())

    assert new.event.key_id != old.event.key_id
    assert isinstance(ledger.get(new.event.id).content, Revealed)
    assert isinstance(ledger.get(old.event.id).content, Forgotten)


@pytest.mark.parametrize(
    ("data_class", "lifetime"),
    [(DataClass.SENSITIVE, timedelta(days=7)), (DataClass.PERSONAL, timedelta(days=90))],
)
def test_payload_is_readable_until_its_lifetime_ends(ledger, clock, data_class, lifetime):
    record = ledger.append(event(data_class=data_class))

    clock.advance(lifetime - timedelta(microseconds=1))
    assert isinstance(ledger.get(record.event.id).content, Revealed)

    clock.advance(timedelta(microseconds=1))
    assert ledger.get(record.event.id).content == Forgotten(ForgetReason.EXPIRED)


def test_public_data_never_expires(ledger, clock):
    record = ledger.append(event(data_class=DataClass.PUBLIC))

    clock.advance(timedelta(days=36500))

    assert isinstance(ledger.get(record.event.id).content, Revealed)


def test_retention_shreds_expired_keys_and_records_it(ledger, clock):
    sensitive = ledger.append(event(data_class=DataClass.SENSITIVE))
    personal = ledger.append(event())
    clock.advance(timedelta(days=7))

    receipt = ledger.enforce_retention()

    assert receipt.key_ids == (sensitive.event.key_id,)
    assert receipt.record is not None
    assert receipt.record.event.session == SYSTEM_SESSION
    assert receipt.record.event.actor == "system"
    assert receipt.record.event.meta["scope"] == "retention"
    assert ledger.get(sensitive.event.id).content == Forgotten(ForgetReason.SHREDDED)
    assert isinstance(ledger.get(personal.event.id).content, Revealed)


def test_retention_with_nothing_expired_writes_nothing(ledger):
    ledger.append(event())

    receipt = ledger.enforce_retention()

    assert receipt.key_ids == ()
    assert receipt.record is None
    assert ledger.verify().events_checked == 1


def test_opening_a_ledger_enforces_retention(open_ledger, clock):
    first = open_ledger()
    record = first.append(event(data_class=DataClass.SENSITIVE))
    first.close()
    clock.advance(timedelta(days=8))

    reopened = open_ledger()

    assert reopened.get(record.event.id).content == Forgotten(ForgetReason.SHREDDED)
    assert [e.record.event.type for e in reopened.iter_events()] == ["chat.message", "redaction"]


def test_an_event_lives_at_most_its_lifetime_with_custom_rotation(open_ledger, clock):
    ledger = open_ledger(
        RetentionPolicy(sensitive=timedelta(hours=10), rotation=timedelta(hours=4))
    )
    early = ledger.append(event(data_class=DataClass.SENSITIVE))
    clock.advance(timedelta(hours=3, minutes=59))
    late = ledger.append(event(data_class=DataClass.SENSITIVE))

    assert late.event.key_id == early.event.key_id
    clock.advance(timedelta(hours=6, minutes=1))
    assert isinstance(ledger.get(late.event.id).content, Forgotten)
