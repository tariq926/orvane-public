"""Metadata schemas must not be able to hold free text, because meta is never encrypted."""

from enum import StrEnum
from typing import Annotated, Literal

import pytest
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    JsonValue,
    PlainSerializer,
    PlainValidator,
    RootModel,
    SkipValidation,
    StringConstraints,
    WrapValidator,
    field_serializer,
)

from orvane.kernel.data_classes import DataClass
from orvane.kernel.event_types import Empty, RedactionMeta
from orvane.kernel.registry import EventSpec
from orvane.kernel.structural import free_text_location, is_anchored

Token = Annotated[str, StringConstraints(pattern=r"^[a-z.]{1,32}$")]
STRICT = ConfigDict(frozen=True, extra="forbid", strict=True)


class Outcome(StrEnum):
    OK = "ok"
    FAILED = "failed"


class Inner(BaseModel):
    model_config = STRICT

    tool: Token


class Structural(BaseModel):
    model_config = STRICT

    tool: Token
    outcome: Outcome
    kind: Literal["file", "folder"]
    count: int
    ratio: float | None = None
    flag: bool = False
    path_ids: tuple[Token, ...] = ()
    pair: tuple[int, Token] = (0, "a")
    inner: Inner | None = None
    counts: dict[Token, int] = {}


class TreeNode(BaseModel):
    model_config = STRICT

    name: Token
    children: tuple["TreeNode", ...] = ()


class FreeString(BaseModel):
    model_config = STRICT

    note: str


class NestedFreeString(BaseModel):
    model_config = STRICT

    inner: FreeString


class LengthOnly(BaseModel):
    model_config = STRICT

    note: Annotated[str, StringConstraints(max_length=8)]


class FreeKeys(BaseModel):
    model_config = STRICT

    counts: dict[str, int]


class AnyValue(BaseModel):
    model_config = STRICT

    value: JsonValue


class IgnoresExtras(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    count: int


class AllowsExtras(BaseModel):
    model_config = ConfigDict(frozen=True, extra="allow")

    count: int


class FreeInUnion(BaseModel):
    model_config = STRICT

    value: int | str


class FreeInList(BaseModel):
    model_config = STRICT

    values: list[str]


class FreeRoot(RootModel[str]):
    pass


@pytest.mark.parametrize("model", [Empty, RedactionMeta, Structural, TreeNode])
def test_schemas_of_numbers_flags_tokens_and_closed_sets_are_structural(model):
    assert free_text_location(model) is None


@pytest.mark.parametrize(
    ("model", "location"),
    [
        (FreeString, "#/properties/note"),
        (NestedFreeString, "#/$defs/FreeString/properties/note"),
        (LengthOnly, "#/properties/note"),
        (FreeKeys, "#/properties/counts/additionalProperties"),
        (AnyValue, "#/$defs/JsonValue"),
        (IgnoresExtras, "#/additionalProperties"),
        (AllowsExtras, "#/additionalProperties"),
        (FreeInUnion, "#/properties/value/anyOf/1"),
        (FreeInList, "#/properties/values/items"),
        (FreeRoot, "#"),
    ],
)
def test_schemas_that_could_hold_free_text_are_located(model, location):
    assert free_text_location(model) == location


def crafted(schema: dict[str, object]) -> type[BaseModel]:
    """A model whose author replaced the generated JSON schema."""

    class Crafted(BaseModel):
        @classmethod
        def model_json_schema(cls, *args, **kwargs):
            return schema

    return Crafted


@pytest.mark.parametrize(
    ("schema", "location"),
    [
        (
            {"type": "object", "properties": {"a": True}, "additionalProperties": False},
            "#/properties/a",
        ),
        ({"type": "object", "properties": [1], "additionalProperties": False}, "#/properties"),
        ({"$ref": "https://example.invalid/schema"}, "#"),
        ({"$ref": "#/$defs/Missing"}, "#/$defs/Missing"),
        ({"anyOf": {"type": "integer"}}, "#/anyOf"),
        ({"type": "array", "prefixItems": {"type": "integer"}}, "#/prefixItems"),
        ({"type": "array", "prefixItems": [{"type": "string"}], "maxItems": 1}, "#/prefixItems/0"),
        ({"type": "array", "prefixItems": [{"type": "integer"}]}, "#/items"),
        ({"type": "array", "prefixItems": [{"type": "integer"}], "maxItems": 1}, None),
    ],
)
def test_hand_written_schemas_are_checked_too(schema, location):
    assert free_text_location(crafted(schema)) == location


def test_specs_refuse_metadata_schemas_that_could_hold_free_text():
    with pytest.raises(ValueError, match=r"free text at #/properties/note"):
        EventSpec(
            event_type="note.created",
            payload=Empty,
            meta=FreeString,
            data_classes=frozenset({DataClass.PUBLIC}),
        )


def test_payload_and_undo_schemas_may_hold_free_text_because_they_are_encrypted():
    EventSpec(
        event_type="note.created",
        payload=FreeString,
        meta=Empty,
        undo=FreeString,
        data_classes=frozenset({DataClass.PUBLIC}),
    )


@pytest.mark.parametrize(
    "pattern",
    [
        r"^[a-z]+$",
        r"\A[a-z]+\z",
        r"^(a|b)$",
        r"^[|]$",
        r"^[]|]$",
        r"^[^|]$",
        r"^[^]|]$",
        r"^\|$",
        r"^$",
    ],
)
def test_patterns_that_must_match_the_whole_string_are_anchored(pattern):
    assert is_anchored(pattern)


@pytest.mark.parametrize(
    "pattern",
    [
        r"[a-z]",
        r"^[a-z]+",
        r"[a-z]+$",
        r"^a|b$",
        r"^(a)|(b)$",
        r"(?m)^[a-z]+$",
        r"^(?x)a#[" "\n" r"|.*$",
        r"^(?i-x:a)|b$",
        r"^[a-z]+\$",
        r"^[a-z]+\\z",
        r"",
    ],
)
def test_patterns_that_could_match_inside_free_text_are_not_anchored(pattern):
    assert not is_anchored(pattern)


class Unanchored(BaseModel):
    model_config = STRICT

    tool: Annotated[str, StringConstraints(pattern=r"[a-z]")]


def test_unanchored_patterns_count_as_free_text():
    assert free_text_location(Unanchored) == "#/properties/tool"


class UnanchoredKeys(BaseModel):
    model_config = STRICT

    counts: dict[Annotated[str, StringConstraints(pattern=r"[a-z]")], int]


class SkipsSchema(BaseModel):
    model_config = STRICT

    kind: Annotated[
        Literal["file", "folder"], WrapValidator(lambda v, h: v if isinstance(v, str) else h(v))
    ]


class ReplacesSchema(BaseModel):
    model_config = STRICT

    kind: Annotated[Literal["file"], PlainValidator(lambda v: v)]


class ChecksFirst(BaseModel):
    model_config = STRICT

    count: Annotated[int, BeforeValidator(lambda v: v)]


def test_unanchored_key_patterns_count_as_free_text():
    assert free_text_location(UnanchoredKeys) == "#/properties/counts/patternProperties/[a-z]"


class SkipsValidation(BaseModel):
    model_config = STRICT

    kind: SkipValidation[Literal["file"]]


class NamedLikeSchemaKeys(BaseModel):
    model_config = STRICT

    type: Literal["file"]
    serialization: Annotated[Literal["file"], WrapValidator(lambda v, h: v)]


@pytest.mark.parametrize(
    ("model", "location"),
    [
        (SkipsSchema, "validator:function-wrap"),
        # A plain validator also erases the field's JSON schema, so the shape check finds it.
        (ReplacesSchema, "#/properties/kind"),
        (SkipsValidation, "validator:any"),
        (NamedLikeSchemaKeys, "validator:function-wrap"),
    ],
)
def test_validators_that_can_skip_the_schema_count_as_free_text(model, location):
    assert free_text_location(model) == location


def test_before_validators_are_allowed_because_the_schema_still_runs():
    assert free_text_location(ChecksFirst) is None


class Serialized(BaseModel):
    model_config = STRICT

    count: Annotated[int, PlainSerializer(lambda v: v)]
    kind: Literal["file", "folder"]

    @field_serializer("kind")
    def _kind(self, kind: str) -> str:
        return kind


def test_serializers_are_allowed_because_they_cannot_widen_validation():
    assert free_text_location(Serialized) is None


def test_specs_explain_that_validators_which_skip_the_schema_are_refused():
    with pytest.raises(ValueError, match="validator of kind function-wrap"):
        EventSpec(
            event_type="note.created",
            payload=Empty,
            meta=SkipsSchema,
            data_classes=frozenset({DataClass.PUBLIC}),
        )


class Pending(BaseModel):
    model_config = STRICT

    later: "NotYetDefined"  # noqa: F821
    # Deliberately unresolved: the spec must report it as a ValueError.


def test_specs_refuse_metadata_schemas_that_are_not_fully_defined():
    with pytest.raises(ValueError, match="not fully defined"):
        EventSpec(
            event_type="note.created",
            payload=Empty,
            meta=Pending,
            data_classes=frozenset({DataClass.PUBLIC}),
        )
