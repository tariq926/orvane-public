"""The event type registry: every event the Ledger stores matches a declared spec (ADR 0004)."""

import json
import re
import tempfile
import traceback
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal

import pytest
from fakes import FakeClock, StaticMasterKeySource
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import (
    BaseModel,
    ConfigDict,
    StringConstraints,
    field_validator,
    model_serializer,
    model_validator,
)

from orvane.kernel.data_classes import DataClass
from orvane.kernel.encoded import MAX_PAYLOAD_BYTES
from orvane.kernel.errors import (
    ActorNotAllowedError,
    DataClassNotAllowedError,
    EventPart,
    EventSchemaError,
    InvalidEventError,
    ReservedEventTypeError,
    SecretDataRefusedError,
    UnknownEventTypeError,
)
from orvane.kernel.event_types import (
    MODEL_CALL_EVENT_TYPE,
    Empty,
    ModelCall,
    RedactionMeta,
    RedactionScope,
)
from orvane.kernel.events import REDACTION_EVENT_TYPE, NewEvent, Revealed, SessionId, SubjectId
from orvane.kernel.ledger import Ledger
from orvane.kernel.registry import REDACTION_SPEC, EventRegistry, EventSpec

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
    event_type="note.pinged", payload=Empty, meta=Empty, data_classes=frozenset({DataClass.PUBLIC})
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
                    meta=Empty,
                    data_classes=frozenset({DataClass.PUBLIC}),
                )
            ]
        )


@pytest.mark.parametrize("name", ["Note.Created", "note..created", "note.", "", "note created"])
def test_spec_types_must_be_dotted_lowercase_names(name):
    with pytest.raises(ValueError, match="event type"):
        EventSpec(
            event_type=name, payload=Empty, meta=Empty, data_classes=frozenset({DataClass.PUBLIC})
        )


def test_a_spec_must_allow_some_data_class():
    with pytest.raises(ValueError, match="data class"):
        EventSpec(event_type="note.created", payload=Empty, meta=Empty, data_classes=frozenset())


def test_no_spec_may_allow_secret_data():
    with pytest.raises(ValueError, match="secret"):
        EventSpec(
            event_type="note.created",
            payload=Empty,
            meta=Empty,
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


@pytest.mark.parametrize(
    "overrides",
    [
        {"payload": {"text": PRIVATE_TEXT, "n": float("nan")}},
        {"payload": {"text": PRIVATE_TEXT + "\ud800"}},
        {"undo": {"restore": PRIVATE_TEXT + "\udfff"}},
    ],
)
def test_values_json_cannot_represent_exactly_are_refused_without_quoting_them(overrides):
    with pytest.raises(InvalidEventError, match="not canonical JSON") as caught:
        REGISTRY.validate(note(**overrides))
    assert_quotes_no_content(caught.value)


def test_validation_returns_the_bytes_that_were_validated():
    encoded = REGISTRY.validate(note())
    assert json.loads(encoded.payload) == {"text": PRIVATE_TEXT}
    assert json.loads(encoded.meta) == {"chars": len(PRIVATE_TEXT)}
    assert encoded.undo is not None
    assert json.loads(encoded.undo) == {"restore": PRIVATE_TEXT}
    assert REGISTRY.validate(note(undo=None)).undo is None


@pytest.mark.parametrize(
    ("meta", "code"),
    [({"chars": True}, "int_type"), ({"chars": 1.0}, "int_type"), ({"chars": "1"}, "int_type")],
)
def test_metadata_is_validated_strictly(meta, code):
    with pytest.raises(EventSchemaError) as caught:
        REGISTRY.validate(note(meta=meta))
    assert caught.value.codes == (code,)


class Prickly(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    text: str

    @field_validator("text")
    @classmethod
    def _refuse(cls, text: str) -> str:
        raise KeyError(text)


def test_schema_validators_that_raise_unexpectedly_refuse_the_event_without_quoting_it():
    prickly = EventRegistry(
        [
            EventSpec(
                event_type="note.prickly",
                payload=Prickly,
                meta=Empty,
                data_classes=frozenset({DataClass.PERSONAL}),
            )
        ]
    )
    with pytest.raises(EventSchemaError) as caught:
        prickly.validate(note(type="note.prickly", meta={}, undo=None))
    assert caught.value.codes == ("validator_failed",)
    assert_quotes_no_content(caught.value)


class BrokenSerializer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    text: str

    @model_serializer
    def _serialize(self) -> dict[str, str]:
        raise KeyError(self.text)


def test_schemas_whose_serializer_fails_refuse_the_event_without_quoting_it():
    broken = EventRegistry(
        [
            EventSpec(
                event_type="note.broken",
                payload=BrokenSerializer,
                meta=Empty,
                data_classes=frozenset({DataClass.PERSONAL}),
            )
        ]
    )
    with pytest.raises(EventSchemaError) as caught:
        broken.validate(note(type="note.broken", meta={}, undo=None))
    assert caught.value.codes == ("validator_failed",)
    assert_quotes_no_content(caught.value)


def test_parsing_a_payload_json_cannot_represent_fails_cleanly():
    with pytest.raises(EventSchemaError) as caught:
        NOTE.parse_payload({"text": float("inf")})
    assert caught.value.codes == ("not_canonical_json",)


# --- Who may write a type ----------------------------------------------------------------------


@pytest.mark.parametrize("actor", ["user", "system", "skill:evil", "channel:email", "agent:mcp:x"])
def test_only_models_may_record_model_calls(actor):
    forged = note(
        type=MODEL_CALL_EVENT_TYPE,
        actor=actor,
        payload={"request": "plan", "response": {"tool": "files.delete"}},
        meta={},
        undo=None,
    )
    with pytest.raises(ActorNotAllowedError):
        REGISTRY.validate(forged)


def test_model_tiers_record_model_calls():
    REGISTRY.validate(
        note(
            type=MODEL_CALL_EVENT_TYPE,
            actor="model:reasoner",
            payload={"request": "plan", "response": None},
            meta={},
            undo=None,
        )
    )


def test_actor_patterns_must_be_valid_regular_expressions():
    with pytest.raises(ValueError, match="actor pattern"):
        EventSpec(
            event_type="note.created",
            payload=Empty,
            meta=Empty,
            data_classes=frozenset({DataClass.PUBLIC}),
            actors="model:(",
        )


def test_payloads_parse_into_their_typed_model():
    assert NOTE.parse_payload({"text": "hi"}) == Note(text="hi")


def test_parsing_a_malformed_payload_fails_without_quoting_it():
    with pytest.raises(EventSchemaError) as caught:
        NOTE.parse_payload({"text": PRIVATE_TEXT, "more": PRIVATE_TEXT})
    assert_quotes_no_content(caught.value)


def test_metadata_parses_into_its_typed_model():
    assert NOTE.parse_meta({"chars": 2}) == NoteMeta(chars=2)


def test_parsing_malformed_metadata_fails_without_quoting_it():
    with pytest.raises(EventSchemaError) as caught:
        NOTE.parse_meta({"chars": PRIVATE_TEXT})
    assert caught.value.part is EventPart.META
    assert_quotes_no_content(caught.value)


def test_parsing_metadata_json_cannot_represent_fails_cleanly():
    with pytest.raises(EventSchemaError) as caught:
        NOTE.parse_meta({"chars": float("nan")})
    assert caught.value.codes == ("not_canonical_json",)


def test_parse_meta_validates_strictly_as_stored():
    with pytest.raises(EventSchemaError) as caught:
        NOTE.parse_meta({"chars": True})
    assert caught.value.codes == ("int_type",)


def test_stored_redaction_metadata_parses_into_its_model(notes_ledger):
    notes_ledger.append(note(session="ses_x"))
    receipt = notes_ledger.forget_subject(
        SubjectId("ses_x"), session=SessionId("ses_admin"), actor="user"
    )
    meta = REDACTION_SPEC.parse_meta(receipt.record.event.meta)
    assert meta.scope is RedactionScope.SUBJECT
    assert meta.keys_shredded == 1


def test_kernel_events_are_validated_too():
    call = ModelCall(request={"prompt": "hi"}, response="hello")
    REGISTRY.validate(
        note(
            type=MODEL_CALL_EVENT_TYPE,
            actor="model:router",
            payload=call.model_dump(mode="json"),
            meta={},
            undo=None,
        )
    )
    with pytest.raises(EventSchemaError):
        REGISTRY.validate(
            note(
                type=MODEL_CALL_EVENT_TYPE,
                actor="model:router",
                payload={"request": 1},
                meta={},
                undo=None,
            )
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


@pytest.mark.parametrize(
    "overrides",
    [
        {"payload": {"text": PRIVATE_TEXT + "\ud800"}},
        {"payload": {"text": PRIVATE_TEXT, "n": float("nan")}},
        {"meta": {"chars": float("inf")}},
    ],
)
def test_the_ledger_refuses_unencodable_events_without_leaking_them(notes_ledger, overrides):
    with pytest.raises(InvalidEventError) as caught:
        notes_ledger.append(note(**overrides))
    assert PRIVATE_TEXT not in "".join(traceback.format_exception(caught.value))
    assert_quotes_no_content(caught.value)
    assert notes_ledger.head_seq() == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"type": REDACTION_EVENT_TYPE},
        {"type": "note.deleted"},
        {"payload": {"text": "x" * (MAX_PAYLOAD_BYTES + 1)}},
        {"payload": {"text": 1}},
    ],
)
def test_the_ledger_refuses_secret_data_before_anything_else(notes_ledger, overrides):
    with pytest.raises(SecretDataRefusedError):
        notes_ledger.append(note(**{**overrides, "data_class": DataClass.SECRET}))
    assert notes_ledger.head_seq() == 0


def test_the_ledger_records_retention_with_well_formed_redactions(notes_ledger, clock):
    notes_ledger.append(note(data_class=DataClass.SENSITIVE))
    clock.advance(timedelta(days=8))

    receipt = notes_ledger.enforce_retention()

    assert receipt.record is not None
    meta = RedactionMeta.model_validate_json(json.dumps(receipt.record.event.meta), strict=True)
    assert meta.scope is RedactionScope.RETENTION
    assert meta.categories == (DataClass.SENSITIVE,)


SEALED = EventSpec(
    event_type="note.sealed",
    payload=Empty,
    meta=Empty,
    data_classes=frozenset({DataClass.PUBLIC}),
    reserved=True,
)


def sealed_note() -> NewEvent:
    return note(type="note.sealed", data_class=DataClass.PUBLIC, payload={}, meta={}, undo=None)


def test_types_a_spec_reserves_cannot_be_appended_by_callers(open_ledger):
    ledger = open_ledger(registry=EventRegistry([SEALED]))
    with pytest.raises(ReservedEventTypeError):
        ledger.append(sealed_note())
    assert ledger.head_seq() == 0


@settings(max_examples=60, deadline=None)
@given(
    text=st.text(max_size=40),
    chars=st.integers(min_value=-(2**63), max_value=2**63),
    restore=st.none() | st.text(max_size=10),
)
def test_what_the_ledger_accepts_is_stored_exactly_and_parses_when_read_back(text, chars, restore):
    undo = None if restore is None else {"restore": restore}
    offered = note(payload={"text": text}, meta={"chars": chars}, undo=undo)
    encoded = REGISTRY.validate(offered)
    with tempfile.TemporaryDirectory() as directory:
        ledger = Ledger(
            Path(directory) / "ledger.db",
            master_keys=StaticMasterKeySource(),
            clock=FakeClock(),
            registry=REGISTRY,
        )
        try:
            record = ledger.append(offered)
            (opened,) = ledger.iter_events()
        finally:
            ledger.close()

    assert isinstance(opened.content, Revealed)
    assert opened.content.payload == offered.payload == json.loads(encoded.payload)
    assert opened.content.undo == offered.undo
    assert dict(record.event.meta) == offered.meta == json.loads(encoded.meta)
    assert NOTE.parse_payload(opened.content.payload) == Note(text=text)


# --- Schemas must accept values unchanged -----------------------------------------------------


class KeepsOnlyCount(BaseModel):
    """Drops every other key before validating, so its schema looks closed but is not."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    count: int

    @model_validator(mode="before")
    @classmethod
    def _keep_count(cls, data: object) -> object:
        return {"count": data["count"]} if isinstance(data, dict) else data


class IgnoresExtras(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore", strict=True)

    count: int


class Strips(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    text: str

    @field_validator("text")
    @classmethod
    def _strip(cls, text: str) -> str:
        return text.strip()


class Measured(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    ratio: float
    unit: Literal["cm", "in"] = "cm"


REWRITING = EventRegistry(
    [
        EventSpec(
            event_type="note.counted",
            payload=IgnoresExtras,
            meta=KeepsOnlyCount,
            undo=Strips,
            data_classes=frozenset({DataClass.PERSONAL}),
        ),
        EventSpec(
            event_type="note.measured",
            payload=Measured,
            meta=Empty,
            data_classes=frozenset({DataClass.PERSONAL}),
        ),
    ]
)


def counted(**overrides) -> NewEvent:
    fields = {"type": "note.counted", "payload": {"count": 1}, "meta": {"count": 1}, "undo": None}
    return note(**{**fields, **overrides})


@pytest.mark.parametrize(
    ("overrides", "part"),
    [
        ({"meta": {"count": 1, "note": PRIVATE_TEXT}}, EventPart.META),
        ({"payload": {"count": 1, "smuggled": PRIVATE_TEXT}}, EventPart.PAYLOAD),
        ({"undo": {"text": f" {PRIVATE_TEXT} "}}, EventPart.UNDO),
    ],
)
def test_schemas_that_accept_values_only_by_changing_them_refuse_the_event(overrides, part):
    REWRITING.validate(counted(undo={"text": PRIVATE_TEXT}))
    with pytest.raises(EventSchemaError) as caught:
        REWRITING.validate(counted(**overrides))
    assert (caught.value.part, caught.value.codes) == (part, ("rewritten_by_schema",))
    assert_quotes_no_content(caught.value)


def test_free_text_hidden_from_a_meta_schema_never_reaches_the_ledger(open_ledger):
    ledger = open_ledger(registry=REWRITING)
    with pytest.raises(EventSchemaError):
        ledger.append(counted(meta={"count": 1, "note": PRIVATE_TEXT}))
    assert ledger.head_seq() == 0


@pytest.mark.parametrize("payload", [{"ratio": 2}, {"ratio": 2.5}, {"ratio": 1, "unit": "in"}])
def test_defaults_and_whole_numbers_for_floats_are_not_mistaken_for_rewrites(payload):
    REWRITING.validate(note(type="note.measured", payload=payload, meta={}, undo=None))


class Flagged(BaseModel):
    """Turns `true` into `1` before validating, which equality alone would not notice."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    count: int

    @field_validator("count", mode="before")
    @classmethod
    def _int(cls, value: object) -> object:
        return int(value) if isinstance(value, bool) else value


def test_booleans_turned_into_numbers_count_as_rewrites():
    flagged = EventRegistry(
        [
            EventSpec(
                event_type="note.flagged",
                payload=Flagged,
                meta=Empty,
                data_classes=frozenset({DataClass.PERSONAL}),
            )
        ]
    )
    flagged.validate(note(type="note.flagged", payload={"count": 1}, meta={}, undo=None))
    with pytest.raises(EventSchemaError) as caught:
        flagged.validate(note(type="note.flagged", payload={"count": True}, meta={}, undo=None))
    assert caught.value.codes == ("rewritten_by_schema",)


KeyedCounts = dict[Annotated[str, StringConstraints(pattern=r"^[a-z]{1,8}$")], int]


class Tally(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    counts: KeyedCounts


def test_metadata_keys_must_match_their_anchored_pattern(open_ledger):
    ledger = open_ledger(
        registry=EventRegistry(
            [
                EventSpec(
                    event_type="note.tallied",
                    payload=Empty,
                    meta=Tally,
                    data_classes=frozenset({DataClass.PUBLIC}),
                )
            ]
        )
    )
    tallied = note(type="note.tallied", data_class=DataClass.PUBLIC, payload={}, undo=None)
    ledger.append(tallied.model_copy(update={"meta": {"counts": {"files": 2}}}))
    with pytest.raises(EventSchemaError):
        ledger.append(
            note(
                type="note.tallied",
                data_class=DataClass.PUBLIC,
                payload={},
                meta={"counts": {"Alice has cancer": 1}},
                undo=None,
            )
        )
    assert ledger.head_seq() == 1
