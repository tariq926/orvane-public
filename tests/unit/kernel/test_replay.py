import traceback
from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import (
    EventSchemaError,
    LedgerError,
    ReplayDivergenceError,
    ReplayError,
    ReplayUnavailableError,
)
from orvane.kernel.event_types import MODEL_CALL_EVENT_TYPE, ModelCall
from orvane.kernel.events import NewEvent, Revealed, SessionId, SubjectId
from orvane.kernel.replay import ReplayTape, model_call_event

SESSION = SessionId("ses_1")
CALLS = [
    ModelCall(request={"prompt": "plan", "tier": "reasoner"}, response={"tool": "files.move"}),
    ModelCall(request={"prompt": "verify", "tier": "router"}, response={"ok": True}),
]


def record_session(ledger, calls=CALLS):
    for call in calls:
        ledger.append(
            model_call_event(
                session=SESSION, actor="model:reasoner", call=call, data_class=DataClass.PERSONAL
            )
        )
        ledger.append(
            NewEvent(
                session=SESSION,
                actor="user",
                type="chat.message",
                data_class=DataClass.PERSONAL,
                payload="noise between calls",
            )
        )


def test_model_call_events_carry_the_given_data_class():
    built = model_call_event(
        session=SESSION, actor="model:router", call=CALLS[0], data_class=DataClass.SENSITIVE
    )

    assert built.type == MODEL_CALL_EVENT_TYPE
    assert built.data_class is DataClass.SENSITIVE
    assert built.payload == {"request": CALLS[0].request, "response": CALLS[0].response}


def test_the_data_class_of_a_model_call_must_be_stated():
    with pytest.raises(TypeError):
        model_call_event(session=SESSION, actor="model:router", call=CALLS[0])


def test_exact_replay_returns_recorded_responses(ledger):
    record_session(ledger)
    tape = ReplayTape.load(ledger, SESSION)

    assert tape.respond({"tier": "reasoner", "prompt": "plan"}) == {"tool": "files.move"}
    assert tape.respond({"prompt": "verify", "tier": "router"}) == {"ok": True}
    tape.finish()


def test_a_changed_request_diverges_at_its_index(ledger):
    record_session(ledger)
    tape = ReplayTape.load(ledger, SESSION)
    tape.respond(CALLS[0].request)

    with pytest.raises(ReplayDivergenceError) as caught:
        tape.respond({"prompt": "something else", "tier": "router"})

    assert caught.value.index == 1
    assert "something else" not in str(caught.value)


def test_an_extra_call_diverges(ledger):
    record_session(ledger)
    tape = ReplayTape.load(ledger, SESSION)
    for call in CALLS:
        tape.respond(call.request)

    with pytest.raises(ReplayDivergenceError) as caught:
        tape.respond({"prompt": "one more"})

    assert caught.value.index == 2


def test_a_missing_call_diverges_at_finish(ledger):
    record_session(ledger)
    tape = ReplayTape.load(ledger, SESSION)
    tape.respond(CALLS[0].request)

    with pytest.raises(ReplayDivergenceError) as caught:
        tape.finish()

    assert caught.value.index == 1
    assert tape.remaining == 1


@pytest.mark.parametrize(
    "request_",
    [{1: "a"}, {"a": (1, 2)}, {"a": {1, 2}}, float("nan"), b"bytes"],
    ids=["int-key", "tuple", "set", "nan", "bytes"],
)
def test_a_request_that_is_not_json_diverges_instead_of_matching(request_):
    tape = ReplayTape([ModelCall(request={"1": "a"}, response="r")])

    with pytest.raises(ReplayDivergenceError) as caught:
        tape.respond(request_)

    assert caught.value.index == 0
    assert caught.value.__cause__ is None
    assert tape.remaining == 1


def test_responses_are_copies_that_cannot_change_the_tape():
    tape = ReplayTape([ModelCall(request=1, response={"items": [1]})] * 2)

    tape.respond(1)["items"].append(2)

    assert tape.respond(1) == {"items": [1]}


def test_other_sessions_are_not_on_the_tape(ledger):
    record_session(ledger)
    ledger.append(
        model_call_event(
            session=SessionId("ses_2"),
            actor="model:router",
            call=CALLS[1],
            data_class=DataClass.PERSONAL,
        )
    )

    assert ReplayTape.load(ledger, SESSION).remaining == 2


def test_a_forgotten_session_cannot_be_replayed(ledger):
    record_session(ledger)
    ledger.forget_subject(SubjectId("ses_1"), session=SESSION, actor="user")

    with pytest.raises(ReplayUnavailableError):
        ReplayTape.load(ledger, SESSION)


MALFORMED_CALL = {"request": "TOP-SECRET-PROMPT", "unexpected": 1}


def test_the_ledger_refuses_malformed_model_calls_without_leaking_them(ledger):
    with pytest.raises(EventSchemaError) as caught:
        ledger.append(
            NewEvent(
                session=SESSION,
                actor="model:router",
                type=MODEL_CALL_EVENT_TYPE,
                data_class=DataClass.PERSONAL,
                payload=MALFORMED_CALL,
            )
        )

    assert "TOP-SECRET" not in "".join(traceback.format_exception(caught.value))
    assert ledger.head_seq() == 0


def test_a_malformed_record_is_unavailable_without_leaking_its_content(ledger):
    record_session(ledger, CALLS[:1])
    recorded = next(ledger.iter_events(session=SESSION))
    malformed = replace(recorded, content=Revealed(payload=MALFORMED_CALL, undo=None))

    with pytest.raises(ReplayUnavailableError) as caught:
        ReplayTape.from_events([malformed])

    rendered = "".join(traceback.format_exception(caught.value))
    assert "TOP-SECRET" not in rendered
    assert caught.value.__cause__ is None


def test_replay_errors_are_not_ledger_errors():
    assert not issubclass(ReplayError, LedgerError)
    assert issubclass(ReplayDivergenceError, ReplayError)
    assert issubclass(ReplayUnavailableError, ReplayError)


def test_model_call_records_reject_unknown_fields():
    with pytest.raises(ValidationError):
        ModelCall(request=1, response=2, unexpected="x")


def test_an_empty_session_gives_an_empty_tape(ledger):
    tape = ReplayTape.load(ledger, SESSION)

    assert tape.remaining == 0
    tape.finish()


json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=8),
    lambda children: (
        st.lists(children, max_size=3) | st.dictionaries(st.text(max_size=5), children, max_size=3)
    ),
    max_leaves=8,
)
recorded_calls = st.lists(
    st.builds(ModelCall, request=json_values, response=json_values), max_size=6
)


@given(recorded_calls)
def test_replaying_the_recorded_requests_returns_the_recorded_responses(calls):
    tape = ReplayTape(calls)

    responses = [tape.respond(call.request) for call in calls]

    assert responses == [call.response for call in calls]
    tape.finish()


@given(recorded_calls.filter(bool), st.data())
def test_the_first_changed_request_is_reported_at_its_index(calls, data):
    index = data.draw(st.integers(min_value=0, max_value=len(calls) - 1))
    changed = {"changed": calls[index].request}
    tape = ReplayTape(calls)
    for call in calls[:index]:
        tape.respond(call.request)

    with pytest.raises(ReplayDivergenceError) as caught:
        tape.respond(changed)

    assert caught.value.index == index
