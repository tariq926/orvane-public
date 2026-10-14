import pytest

from orvane.kernel.data_classes import DataClass
from orvane.kernel.event_types import Empty
from orvane.kernel.events import NewEvent
from orvane.kernel.registry import EventRegistry, EventSpec


def test_kernel_only_append_refuses_ordinary_event_types(ledger):
    ordinary = NewEvent(
        session="ses_1",
        actor="system",
        type="chat.message",
        data_class=DataClass.PUBLIC,
        payload=None,
    )

    with pytest.raises(ValueError, match="not reserved"), ledger._write() as txn:
        txn.append_reserved(ordinary)

    assert ledger.verify().events_checked == 0


def test_the_kernel_appends_reserved_types_without_counting_them_as_forgetting(open_ledger):
    sealed = EventSpec(
        event_type="note.sealed",
        payload=Empty,
        meta=Empty,
        data_classes=frozenset({DataClass.PUBLIC}),
        reserved=True,
    )
    ledger = open_ledger(registry=EventRegistry([sealed]))
    event = NewEvent(
        session="ses_1", actor="system", type="note.sealed", data_class=DataClass.PUBLIC, payload={}
    )

    with ledger._write() as txn:
        txn.append_reserved(event)
        assert not txn.redacted

    assert ledger.head_seq() == 1
    assert ledger.forget_generation == 0
