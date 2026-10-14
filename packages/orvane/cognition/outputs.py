"""What the quarantine tier may return: closed, bounded, typed values (blueprint U7, ADR 0006).

The quarantine tier reads untrusted content, so whatever it returns was written under an
attacker's influence. Its outputs are therefore limited to shapes whose every part is bounded:
enums and literals, numbers, booleans, dates, strings with a maximum length, arrays with a maximum
size, and nested models that forbid undeclared fields. Open dictionaries, unconstrained values,
unbounded text and recursive types are refused when the output model is defined, so a caller
cannot widen the channel by accident. Bounded strings are still attacker-influenced; they reach
the planner only as handles (U7), never as prompt text.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, JsonValue

_BOUNDED_STRING_FORMATS: Final = frozenset({"date", "date-time", "time", "uuid"})
"""String formats whose values have a fixed maximum length."""

_SCALAR_TYPES: Final = frozenset({"integer", "number", "boolean", "null"})


class QuarantineOutput(BaseModel):
    """Base class for every quarantine output model.

    Subclasses are frozen and strict, forbid undeclared fields, and must have a closed, bounded
    JSON schema; defining one that does not raises `TypeError`.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: object) -> None:
        """Check the schema as soon as the subclass is complete, so mistakes fail at import.

        Models with unresolved forward references are checked by `closed_schema` when used.
        """
        super().__pydantic_init_subclass__(**kwargs)
        if cls.__pydantic_complete__:
            closed_schema(cls)


def closed_schema(output: type[QuarantineOutput]) -> dict[str, JsonValue]:
    """Return the validation JSON schema of `output` after checking that it is closed and bounded.

    Raises:
        TypeError: If `output` is not a `QuarantineOutput`, or any part of its schema is open,
            unbounded or recursive. The message names the field and the rule.
    """
    if not (isinstance(output, type) and issubclass(output, QuarantineOutput)):
        raise TypeError("quarantine output models must subclass QuarantineOutput")
    schema = output.model_json_schema(mode="validation")
    definitions = schema.get("$defs", {})
    _check(schema, _Walk(output.__name__, definitions, refs=()))
    return schema


class _Walk:
    """Where the check is in the schema: a readable path, the definitions and the open refs."""

    __slots__ = ("definitions", "path", "refs")

    def __init__(self, path: str, definitions: Mapping[str, Any], refs: tuple[str, ...]) -> None:
        self.path = path
        self.definitions = definitions
        self.refs = refs

    def into(self, step: str) -> _Walk:
        return _Walk(f"{self.path}{step}", self.definitions, self.refs)

    def following(self, ref: str) -> _Walk:
        return _Walk(self.path, self.definitions, (*self.refs, ref))

    def refuse(self, rule: str) -> TypeError:
        return TypeError(f"quarantine output {self.path}: {rule}")


def _check(node: object, walk: _Walk) -> None:
    if not isinstance(node, Mapping):
        raise walk.refuse("is not a schema")
    if "$ref" in node:
        _check_reference(str(node["$ref"]), walk)
    elif any(key in node for key in ("anyOf", "oneOf", "allOf")):
        for key in ("anyOf", "oneOf", "allOf"):
            for branch in node.get(key, ()):
                _check(branch, walk)
    elif "enum" in node or "const" in node or node.get("type") in _SCALAR_TYPES:
        return
    elif node.get("type") == "string":
        _check_string(node, walk)
    elif node.get("type") == "array":
        _check_array(node, walk)
    elif node.get("type") == "object":
        _check_object(node, walk)
    else:
        raise walk.refuse("unconstrained values are not allowed")


def _check_reference(ref: str, walk: _Walk) -> None:
    name = ref.removeprefix("#/$defs/")
    if name in walk.refs:
        raise walk.refuse("recursive types are unbounded")
    _check(walk.definitions[name], walk.following(name))


def _check_string(node: Mapping[str, Any], walk: _Walk) -> None:
    if "maxLength" not in node and node.get("format") not in _BOUNDED_STRING_FORMATS:
        raise walk.refuse("strings need a max_length, a Literal or an enum")


def _check_array(node: Mapping[str, Any], walk: _Walk) -> None:
    if "maxItems" not in node:
        raise walk.refuse("arrays need a max_length")
    for index, item in enumerate(node.get("prefixItems", ())):
        _check(item, walk.into(f"[{index}]"))
    if node.get("items", False) is not False:
        _check(node["items"], walk.into("[]"))


def _check_object(node: Mapping[str, Any], walk: _Walk) -> None:
    if node.get("additionalProperties") is not False:
        raise walk.refuse("objects must be models that forbid undeclared fields")
    for name, field in node.get("properties", {}).items():
        _check(field, walk.into(f".{name}"))
