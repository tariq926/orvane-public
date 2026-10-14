import pytest

from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import NewEvent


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
