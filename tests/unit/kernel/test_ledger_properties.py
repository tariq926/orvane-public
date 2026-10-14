"""Property-based tests: any mix of appends, forgetting, retention and time passing keeps the
Ledger's guarantees."""

import tempfile
from datetime import timedelta
from pathlib import Path

from fakes import FakeClock, StaticMasterKeySource, freeform_registry
from hypothesis import given, settings
from hypothesis import strategies as st

from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import Forgotten, NewEvent, Revealed, SessionId, SubjectId
from orvane.kernel.ledger import Ledger

SESSIONS = ["ses_1", "ses_2", "ses_3"]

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
    session=st.sampled_from(SESSIONS),
    actor=st.sampled_from(["user", "system", "model:reasoner", "skill:files"]),
    type=st.sampled_from(["chat.message", "action.executed", "voice.turn.end"]),
    data_class=st.sampled_from([DataClass.PUBLIC, DataClass.PERSONAL, DataClass.SENSITIVE]),
    payload=json_values,
    meta=st.dictionaries(
        st.from_regex(r"\A[a-z_]{1,8}\Z"),
        st.integers() | st.booleans() | st.none() | st.from_regex(r"\A[A-Za-z0-9_.:-]{0,8}\Z"),
        max_size=3,
    ),
    undo=st.none() | json_values,
)

operations = st.lists(
    st.one_of(
        st.tuples(st.just("append"), new_events),
        st.tuples(st.just("forget"), st.sampled_from(SESSIONS)),
        st.tuples(st.just("advance"), st.integers(min_value=-48, max_value=24 * 10)),
        st.tuples(st.just("retention"), st.none()),
    ),
    max_size=14,
)


def open_temp_ledger(directory: str) -> Ledger:
    return Ledger(
        Path(directory) / "ledger.db",
        master_keys=StaticMasterKeySource(),
        clock=FakeClock(),
        registry=freeform_registry(),
        page_size=3,
    )


@settings(max_examples=60, deadline=None)
@given(operations)
def test_ledger_guarantees_hold_under_any_sequence_of_operations(ops):
    with tempfile.TemporaryDirectory() as directory:
        ledger = open_temp_ledger(directory)
        clock = ledger._clock
        appended, forgotten_after = {}, {}
        try:
            for op, arg in ops:
                if op == "append":
                    record = ledger.append(arg)
                    appended[record.event.id] = arg
                elif op == "forget":
                    ledger.forget_subject(SubjectId(arg), session=SessionId("ses_x"), actor="user")
                    for event_id, event in appended.items():
                        if event.session == arg:
                            forgotten_after.setdefault(event_id, True)
                elif op == "advance":
                    clock.advance(timedelta(hours=arg))
                else:
                    ledger.enforce_retention()

            opened = {o.record.event.id: o for o in ledger.iter_events()}
            report = ledger.verify()

            assert report.events_checked == len(opened)
            assert set(appended) <= set(opened)
            for event_id, event in appended.items():
                content = opened[event_id].content
                if event_id in forgotten_after:
                    assert isinstance(content, Forgotten)
                elif isinstance(content, Revealed):
                    assert content == Revealed(payload=event.payload, undo=event.undo)
                else:
                    assert event.data_class is not DataClass.PUBLIC
        finally:
            ledger.close()
