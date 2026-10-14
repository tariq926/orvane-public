"""Property-based tests: any sequence of valid appends reads back and verifies."""

import tempfile
from pathlib import Path

from fakes import FakeClock, StaticMasterKeySource
from hypothesis import given, settings
from hypothesis import strategies as st

from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import NewEvent, Revealed
from orvane.kernel.ledger import Ledger

json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers(min_value=-(2**63), max_value=2**63)
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=40),
    lambda children: (
        st.lists(children, max_size=4) | st.dictionaries(st.text(max_size=10), children, max_size=4)
    ),
    max_leaves=12,
)

new_events = st.builds(
    NewEvent,
    session=st.sampled_from(["ses_1", "ses_2", "ses_3"]),
    actor=st.sampled_from(["user", "system", "model:reasoner", "skill:files"]),
    type=st.sampled_from(["chat.message", "action.executed", "voice.turn.end"]),
    data_class=st.sampled_from([DataClass.PUBLIC, DataClass.PERSONAL, DataClass.SENSITIVE]),
    payload=json_values,
    meta=st.dictionaries(st.text(min_size=1, max_size=8), json_values, max_size=3),
    undo=st.none() | json_values,
)


@settings(max_examples=40, deadline=None)
@given(st.lists(new_events, max_size=8))
def test_appended_events_read_back_identically_and_verify(events):
    with tempfile.TemporaryDirectory() as directory:
        ledger = Ledger.open(
            Path(directory) / "ledger.db",
            master_keys=StaticMasterKeySource(),
            clock=FakeClock(),
        )
        try:
            records = [ledger.append(event) for event in events]
            opened = list(ledger.iter_events())

            assert [o.record for o in opened] == records
            assert [o.content for o in opened] == [
                Revealed(payload=e.payload, undo=e.undo) for e in events
            ]
            assert ledger.verify().events_checked == len(events)
        finally:
            ledger.close()
