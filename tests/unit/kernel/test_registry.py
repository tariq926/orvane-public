"""The event type registry: every event the Ledger stores matches a declared spec (ADR 0004)."""

import json
import re

import pytest
from pydantic import BaseModel, ConfigDict

from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import (
    DataClassNotAllowedError,
    EventPart,
    EventSchemaError,
    InvalidEventError,
    SecretDataRefusedError,
    UnknownEventTypeError,
)
from orvane.kernel.event_types import MODEL_CALL_EVENT_TYPE, Empty, ModelCall, RedactionMeta
from orvane.kernel.events import REDACTION_EVENT_TYPE, NewEvent, SessionId, SubjectId
from orvane.kernel.registry import EventRegistry, EventSpec

PRIVATE_TEXT = "the launch code is 0000"


class Note(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    text: str


class NoteMeta(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    chars: int


class NoteUndo(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    restore: str


NOTE = EventSpec(
    event_type="note.created",
    payload=Note,
    meta=NoteMeta,
    undo=NoteUndo,
    data_classes=frozenset({DataClass.PERSONAL, DataClass.SENSITIVE}),
)
PING = EventSpec(
    event_type="note.pinged", payload=Empty, data_classes=frozenset({DataClass.PUBLIC})
)

REGISTRY = EventRegistry([NOTE, PING])


def note(**overrides) -> NewEvent:
    fields = {
        "session": "ses_1",
        "actor": "user",
        "type": "note.created",
        "data_class": DataClass.PERSONAL,
        "payload": {"text": PRIVATE_TEXT},
        "meta": {"chars": len(PRIVATE_TEXT)},
        "undo": {"restore": PRIVATE_TEXT},
    }
    fields.update(overrides)
    return NewEvent(**fields)


def assert_quotes_no_content(error: BaseException) -> None:
    assert PRIVATE_TEXT not in str(error)
    assert error.__cause__ is None
    assert error.__context__ is None or error.__suppress_context__


# --- Building a registry ---------------------------------------------------------------------


def test_every_registry_knows_the_kernel_event_types():
    assert EventRegistry().types == {REDACTION_EVENT_TYPE, MODEL_CALL_EVENT_TYPE}
    assert REGISTRY.types == {
        REDACTION_EVENT_TYPE,
        MODEL_CALL_EVENT_TYPE,
        "note.created",
        "note.pinged",
    }


def test_specs_are_looked_up_by_type():
    assert REGISTRY.spec("note.created") is NOTE


def test_looking_up_an_unregistered_type_fails():
    with pytest.raises(UnknownEventTypeError, match=re.escape("note.deleted")):
        REGISTRY.spec("note.deleted")


def test_a_type_cannot_be_registered_twice():
    with pytest.raises(ValueError, match=re.escape("note.created")):
        EventRegistry([NOTE, NOTE])


def test_kernel_types_cannot_be_redefined():
    with pytest.raises(ValueError, match="redaction"):
        EventRegistry(
            [
                EventSpec(
                    event_type="redaction",
                    payload=Empty,
                    data_classes=frozenset({DataClass.PUBLIC}),
                )
            ]
        )


@pytest.mark.parametrize("name", ["Note.Created", "note..created", "note.", "", "note created"])
def test_spec_types_must_be_dotted_lowercase_names(name):
    with pytest.raises(ValueError, match="event type"):
        EventSpec(event_type=name, payload=Empty, data_classes=frozenset({DataClass.PUBLIC}))


def test_a_spec_must_allow_some_data_class():
    with pytest.raises(ValueError, match="data class"):
        EventSpec(event_type="note.created", payload=Empty, data_classes=frozenset())


def test_no_spec_may_allow_secret_data():
    with pytest.raises(ValueError, match="secret"):
        EventSpec(
            event_type="note.created",
            payload=Empty,
            data_classes=frozenset({DataClass.PERSONAL, DataClass.SECRET}),
        )


# --- Validating events -----------------------------------------------------------------------


def test_events_matching_their_spec_are_accepted():
    REGISTRY.validate(note())
    REGISTRY.validate(note(data_class=DataClass.SENSITIVE))
    REGISTRY.validate(
        note(type="note.pinged", data_class=DataClass.PUBLIC, payload={}, meta={}, undo=None)
    )


def test_undo_is_optional_even_where_the_spec_has_an_undo_schema():
    REGISTRY.validate(note(undo=None))


def test_unregistered_types_are_refused():
    with pytest.raises(UnknownEventTypeError):
        REGISTRY.validate(note(type="note.deleted"))


def test_secret_data_is_refused_before_anything_else_is_checked():
    with pytest.raises(SecretDataRefusedError):
        REGISTRY.validate(note(type="note.deleted", data_class=DataClass.SECRET))


def test_data_classes_the_spec_does_not_allow_are_refused():
    with pytest.raises(DataClassNotAllowedError, match=re.escape("note.created")) as caught:
        REGISTRY.validate(note(data_class=DataClass.PUBLIC))
    assert isinstance(caught.value, InvalidEventError)


@pytest.mark.parametrize(
    ("overrides", "part", "code"),
    [
        ({"payload": {"text": 7}}, EventPart.PAYLOAD, "string_type"),
        (
            {"payload": {"text": PRIVATE_TEXT, "extra": PRIVATE_TEXT}},
            EventPart.PAYLOAD,
            "extra_forbidden",
        ),
        ({"payload": PRIVATE_TEXT}, EventPart.PAYLOAD, "model_type"),
        ({"payload": {}}, EventPart.PAYLOAD, "missing"),
        ({"meta": {"chars": "23"}}, EventPart.META, "int_type"),
        ({"meta": {}}, EventPart.META, "missing"),
        ({"undo": {"restore": 1}}, EventPart.UNDO, "string_type"),
    ],
)
def test_events_that_do_not_match_their_schema_are_refused_without_quoting_them(
    overrides, part, code
):
    with pytest.raises(EventSchemaError) as caught:
        REGISTRY.validate(note(**overrides))
    error = caught.value
    assert (error.event_type, error.part) == ("note.created", part)
    assert code in error.codes
    assert isinstance(error, InvalidEventError)
    assert_quotes_no_content(error)


def test_types_without_an_undo_schema_carry_no_undo():
    with pytest.raises(EventSchemaError) as caught:
        REGISTRY.validate(
            note(
                type="note.pinged",
                data_class=DataClass.PUBLIC,
                payload={},
                meta={},
                undo=PRIVATE_TEXT,
            )
        )
    assert caught.value.part is EventPart.UNDO
    assert caught.value.codes == ("unexpected",)
    assert_quotes_no_content(caught.value)


def test_types_without_a_meta_schema_carry_no_meta():
    with pytest.raises(EventSchemaError) as caught:
        REGISTRY.validate(
            note(
                type="note.pinged",
                data_class=DataClass.PUBLIC,
                payload={},
                meta={"x": 1},
                undo=None,
            )
        )
    assert caught.value.part is EventPart.META


def test_values_json_cannot_represent_exactly_are_refused():
    with pytest.raises(EventSchemaError) as caught:
        REGISTRY.validate(note(payload={"text": float("nan")}))
    assert caught.value.codes == ("not_canonical_json",)


def test_payloads_parse_into_their_typed_model():
    assert NOTE.parse_payload({"text": "hi"}) == Note(text="hi")


def test_parsing_a_malformed_payload_fails_without_quoting_it():
    with pytest.raises(EventSchemaError) as caught:
        NOTE.parse_payload({"text": PRIVATE_TEXT, "more": PRIVATE_TEXT})
    assert_quotes_no_content(caught.value)


def test_kernel_events_are_validated_too():
    call = ModelCall(request={"prompt": "hi"}, response="hello")
    REGISTRY.validate(
        note(type=MODEL_CALL_EVENT_TYPE, payload=call.model_dump(mode="json"), meta={}, undo=None)
    )
    with pytest.raises(EventSchemaError):
        REGISTRY.validate(
            note(type=MODEL_CALL_EVENT_TYPE, payload={"request": 1}, meta={}, undo=None)
        )


# --- The Ledger enforces the registry -----------------------------------------------------------


@pytest.fixture
def notes_ledger(open_ledger):
    return open_ledger(registry=REGISTRY)


def test_the_ledger_stores_events_that_match_their_spec(notes_ledger):
    record = notes_ledger.append(note())
    assert record.event.type == "note.created"
    assert record.event.meta == {"chars": len(PRIVATE_TEXT)}


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "note.deleted"},
        {"data_class": DataClass.PUBLIC},
        {"payload": {"text": 1}},
        {"meta": {"chars": "x"}},
        {"undo": {"restore": 2}},
    ],
)
def test_the_ledger_writes_nothing_for_an_event_its_registry_refuses(notes_ledger, bad):
    notes_ledger.append(note())
    head = notes_ledger.head_seq()
    with pytest.raises(InvalidEventError) as caught:
        notes_ledger.append(note(**bad))
    assert notes_ledger.head_seq() == head
    assert_quotes_no_content(caught.value)


def test_the_ledger_records_forgetting_with_well_formed_redactions(notes_ledger):
    notes_ledger.append(note())
    receipt = notes_ledger.forget_subject(
        SubjectId("ses_1"), session=SessionId("ses_2"), actor="user"
    )

    assert receipt.record is not None
    meta = RedactionMeta.model_validate_json(json.dumps(receipt.record.event.meta), strict=True)
    assert meta.keys_shredded == len(meta.key_ids) == 1
    assert meta.categories == (DataClass.PERSONAL,)
