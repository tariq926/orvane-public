"""Quarantine outputs are closed and bounded: open or unbounded shapes are refused at definition."""

from __future__ import annotations

import datetime
import uuid
from enum import StrEnum
from typing import Any, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from orvane.cognition.outputs import QuarantineOutput, closed_schema


class Verdict(StrEnum):
    SAFE = "safe"
    PHISHING = "phishing"


class Sender(QuarantineOutput):
    name: str = Field(max_length=120)
    domain_known: bool


class EmailReport(QuarantineOutput):
    verdict: Verdict
    confidence: float = Field(ge=0, le=1)
    urgency: Literal["low", "high"]
    received: datetime.date
    sent_at: datetime.datetime | None = None
    message_id: uuid.UUID
    sender: Sender
    score_pair: tuple[int, int]
    labels: tuple[Verdict, ...] = Field(default=(), max_length=4)
    summary: str = Field(max_length=280)


def test_closed_bounded_models_are_accepted_and_their_schema_returned():
    schema = closed_schema(EmailReport)
    assert schema == EmailReport.model_json_schema(mode="validation")
    assert schema["additionalProperties"] is False


def test_outputs_are_frozen_strict_and_closed():
    report = Sender(name="Ann", domain_known=True)
    with pytest.raises(ValueError, match="frozen"):
        report.name = "Eve"
    with pytest.raises(ValueError, match="Extra inputs"):
        Sender.model_validate({"name": "Ann", "domain_known": True, "x": 1})
    with pytest.raises(ValueError, match="boolean"):
        Sender.model_validate({"name": "Ann", "domain_known": "yes"})


def define(annotation: Any, field: Any = ..., **config: Any) -> type[QuarantineOutput]:
    """Define a one-field quarantine output called `Probe`."""
    namespace: dict[str, Any] = {"__annotations__": {"value": annotation}, "value": field}
    if config:
        namespace["model_config"] = ConfigDict(**config)
    return type("Probe", (QuarantineOutput,), namespace)


@pytest.mark.parametrize(
    ("annotation", "rule"),
    [
        (str, "strings need a max_length"),
        (str | None, "strings need a max_length"),
        (list[int], "arrays need a max_length"),
        (tuple[str, ...], "arrays need a max_length"),
        (dict[str, int], "objects must be models that forbid undeclared fields"),
        (JsonValue, "unconstrained values are not allowed"),
        (Any, "unconstrained values are not allowed"),
        (bytes, "strings need a max_length"),
    ],
)
def test_open_or_unbounded_fields_are_refused_at_definition(annotation, rule):
    with pytest.raises(TypeError, match=rf"quarantine output Probe\.value: {rule}"):
        define(annotation)


def test_bounded_containers_of_unbounded_items_are_refused():
    with pytest.raises(TypeError, match=r"Probe.value\[\]: strings need a max_length"):
        define(list[str], Field(max_length=3))


def test_fixed_tuples_check_each_position():
    with pytest.raises(TypeError, match=r"Probe.value\[1\]: strings need a max_length"):
        define(tuple[int, str])


@pytest.mark.parametrize(
    ("extra", "rule"),
    [
        ({"anyOf": [True]}, "is not a schema"),
        ({"oneOf": [{"type": "string"}]}, "strings need a max_length"),
        ({"allOf": [{}]}, "unconstrained values are not allowed"),
    ],
)
def test_customised_schemas_are_checked_like_generated_ones(extra, rule):
    with pytest.raises(TypeError, match=rule):
        define(int, Field(json_schema_extra=extra))


def test_nested_models_must_be_closed_too():
    class Loose(BaseModel):
        note: str = Field(max_length=10)

    with pytest.raises(TypeError, match=r"Probe\.value: objects must be models that forbid"):
        define(Loose)


def test_permissive_configuration_is_refused():
    with pytest.raises(TypeError, match="objects must be models that forbid"):
        define(bool, extra="allow")


def test_recursive_models_are_refused():
    with pytest.raises(TypeError, match="recursive types are unbounded"):

        class Thread(QuarantineOutput):
            replies: tuple[Thread, ...] = Field(default=(), max_length=2)

        closed_schema(Thread)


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


def test_only_quarantine_outputs_have_a_closed_schema():
    class Plain(BaseModel):
        flag: bool

    with pytest.raises(TypeError, match="must subclass QuarantineOutput"):
        closed_schema(Plain)
    with pytest.raises(TypeError, match="must subclass QuarantineOutput"):
        closed_schema(Sender(name="x", domain_known=True))
