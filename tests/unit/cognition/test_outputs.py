"""Quarantine outputs are closed and bounded: open or unbounded shapes are refused at definition."""

from __future__ import annotations

import datetime
import uuid
from enum import IntEnum, StrEnum
from typing import Annotated, Any, Literal

import pytest
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    PlainValidator,
    WithJsonSchema,
    WrapValidator,
    model_validator,
)

from orvane.cognition.outputs import (
    MAX_OUTPUT_INTEGER,
    MAX_OUTPUT_ITEMS,
    MAX_OUTPUT_TEXT_CHARS,
    QuarantineOutput,
    closed_schema,
)


class Verdict(StrEnum):
    SAFE = "safe"
    PHISHING = "phishing"


class Priority(IntEnum):
    LOW = 1
    HIGH = 2


class Sender(QuarantineOutput):
    name: str = Field(max_length=120)
    domain_known: bool


class Closed(BaseModel):
    """A nested model that is not a QuarantineOutput but is closed and finite."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    ratio: float


class EmailReport(QuarantineOutput):
    verdict: Verdict
    priority: Priority
    confidence: float = Field(ge=0, le=1)
    urgency: Literal["low", "high"]
    received: datetime.date
    sent_at: datetime.datetime | None = None
    at: datetime.time
    message_id: uuid.UUID
    sender: Sender
    extra: Closed
    score_pair: tuple[Annotated[int, Field(ge=0, le=10)], Verdict]
    labels: tuple[Verdict, ...] = Field(default=(), max_length=4)
    senders: list[Sender] = Field(default=[], max_length=MAX_OUTPUT_ITEMS)
    choice: Sender | Verdict
    summary: Annotated[str, Field(max_length=MAX_OUTPUT_TEXT_CHARS), AfterValidator(str.strip)]
    count: int = Field(gt=-MAX_OUTPUT_INTEGER, lt=MAX_OUTPUT_INTEGER)


def define(annotation: Any, field: Any = ..., **config: Any) -> type[QuarantineOutput]:
    """Define a one-field quarantine output called `Probe`."""
    namespace: dict[str, Any] = {"__annotations__": {"value": annotation}, "value": field}
    if config:
        namespace["model_config"] = ConfigDict(**config)
    return type("Probe", (QuarantineOutput,), namespace)


def refused(annotation: Any, field: Any = ..., **config: Any) -> str:
    with pytest.raises(TypeError) as caught:
        define(annotation, field, **config)
    return str(caught.value)


def test_closed_bounded_models_are_accepted_and_their_json_schema_returned():
    schema = closed_schema(EmailReport)
    assert schema == EmailReport.model_json_schema(mode="validation")
    assert schema["additionalProperties"] is False


def test_outputs_are_frozen_strict_closed_and_finite():
    report = Sender(name="Ann", domain_known=True)
    with pytest.raises(ValueError, match="frozen"):
        report.name = "Eve"
    with pytest.raises(ValueError, match="Extra inputs"):
        Sender.model_validate({"name": "Ann", "domain_known": True, "x": 1})
    with pytest.raises(ValueError, match="boolean"):
        Sender.model_validate({"name": "Ann", "domain_known": "yes"})
    with pytest.raises(ValueError, match="finite"):
        define(float).model_validate({"value": float("nan")})


@pytest.mark.parametrize(
    ("annotation", "field", "rule"),
    [
        (str, ..., f"strings need a max_length of at most {MAX_OUTPUT_TEXT_CHARS}"),
        (str, Field(max_length=MAX_OUTPUT_TEXT_CHARS + 1), "strings need a max_length"),
        (str | None, None, "strings need a max_length"),
        (list[bool], ..., f"arrays need a max_length of at most {MAX_OUTPUT_ITEMS}"),
        (list[bool], Field(max_length=MAX_OUTPUT_ITEMS + 1), "arrays need a max_length"),
        (tuple[bool, ...], ..., "arrays need a max_length"),
        (frozenset[Verdict], ..., "arrays need a max_length"),
        (int, ..., "integers need lower and upper bounds"),
        (int, Field(ge=0), "integers need lower and upper bounds"),
        (int, Field(le=0), "integers need lower and upper bounds"),
        (int, Field(ge=0, le=MAX_OUTPUT_INTEGER + 1), "integer bounds must be within"),
        (int, Field(gt=-(MAX_OUTPUT_INTEGER + 2), lt=0), "integer bounds must be within"),
        (float, Field(allow_inf_nan=True), "floats must be finite"),
        (dict[str, bool], ..., "dict values are not allowed"),
        (Any, ..., "any values are not allowed"),
        (bytes, ..., "bytes values are not allowed"),
        (JsonValue, ..., "not allowed"),
    ],
)
def test_open_or_unbounded_fields_are_refused_at_definition(annotation, field, rule):
    message = refused(annotation, field)
    assert message.startswith("quarantine output Probe.value")
    assert rule in message


def test_items_of_bounded_arrays_must_be_bounded_too():
    message = refused(list[str], Field(max_length=3))
    assert "Probe.value[]: strings need a max_length" in message


def test_arrays_without_an_item_type_are_refused():
    assert "Probe.value[]: any values are not allowed" in refused(list, Field(max_length=3))


def test_fixed_tuples_check_each_position():
    assert "Probe.value[1]: strings need a max_length" in refused(tuple[bool, str])


def test_union_members_are_each_checked():
    assert "strings need a max_length" in refused(bool | str)


class Approved(QuarantineOutput):
    kind: Literal["approved"]
    by: str = Field(max_length=40)


class Rejected(QuarantineOutput):
    kind: Literal["rejected"]
    reason: str = Field(max_length=200)


class Open(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["open"]
    note: str


def test_discriminated_unions_of_closed_models_are_allowed():
    assert define(Annotated[Approved | Rejected, Field(discriminator="kind")])


def test_discriminated_unions_check_every_member():
    message = refused(Annotated[Approved | Open, Field(discriminator="kind")])
    assert "Probe.value.note: strings need a max_length" in message


@pytest.mark.parametrize(
    "annotation",
    [
        Annotated[str, Field(json_schema_extra={"maxLength": 5})],
        Annotated[str, WithJsonSchema({"type": "string", "maxLength": 5})],
        Annotated[Any, WithJsonSchema({"type": "integer"})],
    ],
)
def test_json_schemas_that_claim_bounds_validation_lacks_are_refused(annotation):
    assert "Probe.value" in refused(annotation)


@pytest.mark.parametrize(
    "validator",
    [BeforeValidator(lambda v: v), WrapValidator(lambda v, h: h(v)), PlainValidator(str)],
)
def test_validators_that_replace_type_checks_are_refused(validator):
    message = refused(Annotated[str, Field(max_length=5), validator])
    assert "validators that run before or instead of type checks" in message


def test_validators_that_run_after_type_checks_are_allowed():
    assert define(Annotated[str, Field(max_length=5), AfterValidator(str.upper)])


def test_model_validators_that_run_after_type_checks_are_allowed():
    class Window(QuarantineOutput):
        start: int = Field(ge=0, le=100)
        end: int = Field(ge=0, le=100)

        @model_validator(mode="after")
        def _ordered(self) -> Window:
            if self.end < self.start:
                raise ValueError("end before start")
            return self

    class Report(QuarantineOutput):
        window: Window
        windows: tuple[Window, ...] = Field(default=(), max_length=2)

    assert closed_schema(Report)
    with pytest.raises(ValueError, match="end before start"):
        Window(start=5, end=1)


def test_model_validators_that_see_raw_input_are_refused():
    with pytest.raises(TypeError, match="validators that run before or instead"):

        class Sneaky(QuarantineOutput):
            flag: bool

            @model_validator(mode="before")
            @classmethod
            def _anything(cls, data: object) -> object:
                return data


def test_nested_models_must_be_closed():
    class Loose(BaseModel):
        flag: bool

    assert "Probe.value: models must forbid undeclared fields" in refused(Loose)


def test_nested_models_must_forbid_non_finite_floats():
    class Infinite(BaseModel):
        model_config = ConfigDict(extra="forbid")

        ratio: float

    assert "Probe.value.ratio: floats must be finite" in refused(Infinite)


def test_permissive_configuration_is_refused():
    assert "models must forbid undeclared fields" in refused(bool, extra="allow")


def test_recursive_models_are_refused():
    with pytest.raises(TypeError, match="recursive types are unbounded"):

        class Thread(QuarantineOutput):
            replies: tuple[Thread, ...] = Field(default=(), max_length=2)


def test_models_completed_later_are_checked_when_used():
    class Later(QuarantineOutput):
        part: Part
        note: str

    class Part(QuarantineOutput):
        flag: bool

    assert not Later.__pydantic_complete__
    Later.model_rebuild()
    with pytest.raises(TypeError, match=r"Later\.note: strings need a max_length"):
        closed_schema(Later)


def test_models_that_never_resolve_are_refused_by_name():
    class Dangling(QuarantineOutput):
        part: Nowhere  # noqa: F821 - the name is undefined on purpose

    with pytest.raises(TypeError, match="Dangling: has unresolved forward references"):
        closed_schema(Dangling)


def test_only_quarantine_outputs_have_a_closed_schema():
    class Plain(BaseModel):
        flag: bool

    with pytest.raises(TypeError, match="must subclass QuarantineOutput"):
        closed_schema(Plain)
    with pytest.raises(TypeError, match="must subclass QuarantineOutput"):
        closed_schema(Sender(name="x", domain_known=True))
