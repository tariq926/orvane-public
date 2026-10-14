import pytest
from pydantic import ValidationError

from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import ReplayDivergenceError, ReplayUnavailableError
from orvane.kernel.events import NewEvent, SessionId, SubjectId
from orvane.kernel.replay import MODEL_CALL_EVENT_TYPE, ModelCall, ReplayTape, model_call_event

SESSION = SessionId("ses_1")
CALLS = [
    ModelCall(request={"prompt": "plan", "tier": "reasoner"}, response={"tool": "files.move"}),
    ModelCall(request={"prompt": "verify", "tier": "router"}, response={"ok": True}),
]


def record_session(ledger, calls=CALLS):
    for call in calls:
        ledger.append(model_call_event(session=SESSION, actor="model:reasoner", call=call))
        ledger.append(
            NewEvent(
                session=SESSION,
                actor="user",
                type="chat.message",
                data_class=DataClass.PERSONAL,
                payload="noise between calls",
            )
        )


def test_model_call_events_are_personal_by_default_and_typed():
    built = model_call_event(session=SESSION, actor="model:router", call=CALLS[0])

    assert built.type == MODEL_CALL_EVENT_TYPE
    assert built.data_class is DataClass.PERSONAL
    assert built.payload == {"request": CALLS[0].request, "response": CALLS[0].response}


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


def test_other_sessions_are_not_on_the_tape(ledger):
    record_session(ledger)
    ledger.append(model_call_event(session=SessionId("ses_2"), actor="model:router", call=CALLS[1]))

    assert ReplayTape.load(ledger, SESSION).remaining == 2


def test_a_forgotten_session_cannot_be_replayed(ledger):
    record_session(ledger)
    ledger.forget_subject(SubjectId("ses_1"), session=SESSION, actor="user")

    with pytest.raises(ReplayUnavailableError):
        ReplayTape.load(ledger, SESSION)


def test_a_malformed_model_call_record_is_unavailable(ledger):
    ledger.append(
        NewEvent(
            session=SESSION,
            actor="model:router",
            type=MODEL_CALL_EVENT_TYPE,
            data_class=DataClass.PERSONAL,
            payload={"request": "only half"},
        )
    )

    with pytest.raises(ReplayUnavailableError):
        ReplayTape.load(ledger, SESSION)


def test_model_call_records_reject_unknown_fields():
    with pytest.raises(ValidationError):
        ModelCall(request=1, response=2, unexpected="x")


def test_an_empty_session_gives_an_empty_tape(ledger):
    tape = ReplayTape.load(ledger, SESSION)

    assert tape.remaining == 0
    tape.finish()
