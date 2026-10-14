import pytest

from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import SecretDataRefusedError
from orvane.kernel.events import NewEvent, SessionId, SubjectId


def event(**overrides) -> NewEvent:
    fields = {
        "session": "ses_1",
        "actor": "user",
        "type": "chat.message",
        "data_class": DataClass.PERSONAL,
        "payload": None,
    }
    fields.update(overrides)
    return NewEvent(**fields)


def test_listeners_hear_the_new_head_after_each_commit(ledger):
    heads = []
    ledger.add_commit_listener(heads.append)

    ledger.append(event())
    ledger.append(event())
    ledger.forget_subject(SubjectId("ses_1"), session=SessionId("ses_1"), actor="user")

    assert heads == [1, 2, 3]


def test_writes_that_append_nothing_notify_nobody(ledger):
    heads = []
    ledger.add_commit_listener(heads.append)

    ledger.enforce_retention()
    ledger.forget_subject(SubjectId("nobody"), session=SessionId("ses_1"), actor="user")

    assert heads == []


def test_failed_writes_notify_nobody(ledger):
    heads = []
    ledger.add_commit_listener(heads.append)

    with pytest.raises(SecretDataRefusedError):
        ledger.append(event(data_class=DataClass.SECRET))

    assert heads == []


def test_a_failing_listener_does_not_fail_the_append_or_other_listeners(ledger):
    heads = []

    def broken(seq: int) -> None:
        raise RuntimeError("listener bug")

    ledger.add_commit_listener(broken)
    ledger.add_commit_listener(heads.append)

    record = ledger.append(event())

    assert record.seq == 1
    assert heads == [1]


def test_removed_listeners_are_not_called(ledger):
    heads = []
    ledger.add_commit_listener(heads.append)
    ledger.remove_commit_listener(heads.append)

    ledger.append(event())

    assert heads == []


def test_listeners_can_read_the_ledger_without_deadlock(ledger):
    seen = []
    ledger.add_commit_listener(lambda seq: seen.append(ledger.head_seq()))

    ledger.append(event())

    assert seen == [1]


def test_head_seq_tracks_the_chain(ledger):
    assert ledger.head_seq() == 0
    ledger.append(event())
    assert ledger.head_seq() == 1
