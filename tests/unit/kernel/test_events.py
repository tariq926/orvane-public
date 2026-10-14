import pytest
from pydantic import ValidationError

from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import NewEvent, SessionId, SubjectId, new_event_id, new_key_id


def make(**overrides):
    fields = {
        "session": "ses_1",
        "actor": "user",
        "type": "chat.message",
        "data_class": DataClass.PERSONAL,
        "payload": {"text": "hello"},
    }
    fields.update(overrides)
    return NewEvent(**fields)


def test_minimal_event_has_safe_defaults():
    event = make()

    assert event.meta == {}
    assert event.taint == frozenset()
    assert event.undo is None
    assert event.caused_by is None


def test_subject_defaults_to_the_session():
    assert make().effective_subject == SubjectId("ses_1")
    assert make(subject="contact_7").effective_subject == SubjectId("contact_7")


@pytest.mark.parametrize(
    "actor",
    [
        "user",
        "system",
        "model:reasoner",
        "skill:files",
        "channel:telegram",
        "agent:mcp:claude-code",
    ],
)
def test_blueprint_actors_are_accepted(actor):
    assert make(actor=actor).actor == actor


@pytest.mark.parametrize("actor", ["", "root", "model:", "skill:Files", "user ", "agent:claude"])
def test_malformed_actors_are_rejected(actor):
    with pytest.raises(ValidationError):
        make(actor=actor)


@pytest.mark.parametrize("event_type", ["action.executed", "voice.turn.end", "redaction"])
def test_dotted_lowercase_types_are_accepted(event_type):
    assert make(type=event_type).type == event_type


@pytest.mark.parametrize("event_type", ["", "Action.Executed", "action..executed", ".x", "a b"])
def test_malformed_types_are_rejected(event_type):
    with pytest.raises(ValidationError):
        make(type=event_type)


@pytest.mark.parametrize("session", ["", "has space", "x" * 129, "semi;colon"])
def test_malformed_identifiers_are_rejected(session):
    with pytest.raises(ValidationError):
        make(session=session)


def test_taint_labels_must_name_an_untrusted_source():
    assert make(taint={"untrusted:web"}).taint == frozenset({"untrusted:web"})
    with pytest.raises(ValidationError):
        make(taint={"web"})


def test_caused_by_must_be_an_event_id():
    parent = new_event_id()

    assert make(caused_by=parent).caused_by == parent
    with pytest.raises(ValidationError):
        make(caused_by="not-an-event")


def test_unknown_fields_are_rejected():
    with pytest.raises(ValidationError):
        make(hash="forged")


def test_events_are_immutable():
    event = make()

    with pytest.raises(ValidationError):
        event.type = "other.type"


def test_strings_are_not_coerced_into_data_classes():
    with pytest.raises(ValidationError):
        make(data_class="personal")


def test_generated_ids_are_unique_and_prefixed():
    event_ids = {new_event_id() for _ in range(1000)}
    key_id = new_key_id()

    assert len(event_ids) == 1000
    assert all(event_id.startswith("evt_") and len(event_id) == 36 for event_id in event_ids)
    assert key_id.startswith("key_")
    assert len(key_id) == 36


def test_session_id_is_a_plain_string_at_runtime():
    assert SessionId("ses_1") == "ses_1"
