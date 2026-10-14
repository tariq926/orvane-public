"""What the quarantine tier may return: closed, bounded, typed values (blueprint U7, ADR 0006).

The quarantine tier reads untrusted content, so whatever it returns was written under an
attacker's influence. Its outputs are therefore limited to shapes whose every part is bounded:
enums and literals, bounded integers, finite floats, booleans, dates, times, UUIDs, strings and
arrays with a capped maximum length, and nested models that forbid undeclared fields. Anything
else (open dictionaries, unconstrained values, unbounded text, recursion, custom validators that
replace type checks) is refused when the output model is defined.

The check walks the model's validator (its pydantic core schema), not its JSON schema: a JSON
schema can be customised to claim bounds that validation does not enforce. Bounded strings are
still attacker-influenced; they reach the planner only as handles (U7), never as prompt text.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, JsonValue

MAX_OUTPUT_TEXT_CHARS: Final = 4096
"""Largest `max_length` a quarantine output string may declare."""

MAX_OUTPUT_ITEMS: Final = 256
"""Largest `max_length` a quarantine output array may declare."""

MAX_OUTPUT_INTEGER: Final = 2**53
"""Largest magnitude a quarantine output integer bound may have; larger is not exact in JSON."""

_LEAVES: Final = frozenset({"bool", "none", "date", "datetime", "time", "uuid", "literal", "enum"})
"""Validator types whose values are bounded by construction."""

_REPLACING_VALIDATORS: Final = frozenset({"function-before", "function-wrap", "function-plain"})
"""Validator types that see or replace the raw input, so the inner type no longer bounds it."""


class QuarantineOutput(BaseModel):
    """Base class for every quarantine output model.

    Subclasses are frozen and strict, forbid undeclared fields and non-finite floats, and must be
    closed and bounded throughout; defining one that is not raises `TypeError`.
    """

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", allow_inf_nan=False)

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: object) -> None:
        """Check the subclass as soon as it is complete, so mistakes fail at import.

        Models with unresolved forward references are checked by `closed_schema` when used.
        """
        super().__pydantic_init_subclass__(**kwargs)
        if cls.__pydantic_complete__:
            closed_schema(cls)


def closed_schema(output: type[QuarantineOutput]) -> dict[str, JsonValue]:
    """Check that `output` validates only closed, bounded values, and return its JSON schema.

    The JSON schema is what the runtime uses to constrain generation; the check itself is on the
    validator, which is what decides what `extract` accepts.

    Raises:
        TypeError: If `output` is not a `QuarantineOutput`, has unresolved forward references,
            or anything it validates is open, unbounded, recursive or hidden behind a custom
            validator. The message names the field and the rule.
    """
    if not (isinstance(output, type) and issubclass(output, QuarantineOutput)):
        raise TypeError("quarantine output models must subclass QuarantineOutput")
    if not output.__pydantic_complete__ and not output.model_rebuild(raise_errors=False):
        raise TypeError(f"quarantine output {output.__name__}: has unresolved forward references")
    _check(output.__pydantic_core_schema__, _Walk(output.__name__))
    return output.model_json_schema(mode="validation")


@dataclass(frozen=True, slots=True)
class _Walk:
    """Where the check is: a readable path, known definitions, open refs, and float policy."""

    path: str
    definitions: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    refs: tuple[str, ...] = ()
    floats_finite: bool = False

    def into(self, step: str) -> _Walk:
        return replace(self, path=f"{self.path}{step}")

    def defining(self, definitions: Mapping[str, Mapping[str, Any]]) -> _Walk:
        return replace(self, definitions={**self.definitions, **definitions})

    def entering(self, ref: str) -> _Walk:
        return replace(self, refs=(*self.refs, ref))

    def inside_model(self, config: Mapping[str, Any]) -> _Walk:
        return replace(self, floats_finite=config.get("allow_inf_nan", True) is False)

    def refuse(self, rule: str) -> TypeError:
        return TypeError(f"quarantine output {self.path}: {rule}")


def _check(schema: Mapping[str, Any], walk: _Walk) -> None:
    if "ref" in schema:
        walk = walk.entering(schema["ref"])
    kind = schema["type"]
    if kind in _LEAVES:
        return
    if kind in _REPLACING_VALIDATORS:
        raise walk.refuse("validators that run before or instead of type checks are not allowed")
    check = _CHECKS.get(kind)
    if check is None:
        raise walk.refuse(f"{kind} values are not allowed")
    check(schema, walk)


def _check_definitions(schema: Mapping[str, Any], walk: _Walk) -> None:
    definitions = {definition["ref"]: definition for definition in schema["definitions"]}
    _check(schema["schema"], walk.defining(definitions))


def _check_wrapped(schema: Mapping[str, Any], walk: _Walk) -> None:
    _check(schema["schema"], walk)


def _check_union(schema: Mapping[str, Any], walk: _Walk) -> None:
    for choice in schema["choices"]:
        _check(choice[0] if isinstance(choice, tuple) else choice, walk)


def _check_tagged_union(schema: Mapping[str, Any], walk: _Walk) -> None:
    for choice in schema["choices"].values():
        _check(choice, walk)


def _check_string(schema: Mapping[str, Any], walk: _Walk) -> None:
    _check_bounded_length(schema, walk, MAX_OUTPUT_TEXT_CHARS, "strings")


def _check_reference(schema: Mapping[str, Any], walk: _Walk) -> None:
    ref = schema["schema_ref"]
    if ref in walk.refs:
        raise walk.refuse("recursive types are unbounded")
    _check(walk.definitions[ref], walk.entering(ref))


def _check_model(schema: Mapping[str, Any], walk: _Walk) -> None:
    config = schema.get("config", {})
    if config.get("extra_fields_behavior") != "forbid":
        raise walk.refuse("models must forbid undeclared fields")
    _check(schema["schema"], walk.inside_model(config))


def _check_fields(schema: Mapping[str, Any], walk: _Walk) -> None:
    for name, model_field in schema["fields"].items():
        _check(model_field["schema"], walk.into(f".{name}"))


def _check_integer(schema: Mapping[str, Any], walk: _Walk) -> None:
    lower = schema.get("ge", schema.get("gt"))
    upper = schema.get("le", schema.get("lt"))
    if lower is None or upper is None:
        raise walk.refuse("integers need lower and upper bounds (ge and le)")
    if max(abs(lower), abs(upper)) > MAX_OUTPUT_INTEGER:
        raise walk.refuse(f"integer bounds must be within {MAX_OUTPUT_INTEGER}")


def _check_float(schema: Mapping[str, Any], walk: _Walk) -> None:
    allows_inf_nan = schema.get("allow_inf_nan", not walk.floats_finite)
    if allows_inf_nan is not False:
        raise walk.refuse("floats must be finite (allow_inf_nan=False)")


def _check_bounded_length(schema: Mapping[str, Any], walk: _Walk, cap: int, what: str) -> None:
    max_length = schema.get("max_length")
    if max_length is None or max_length > cap:
        raise walk.refuse(f"{what} need a max_length of at most {cap}")


def _check_sequence(schema: Mapping[str, Any], walk: _Walk) -> None:
    items = schema["items_schema"]
    fixed_tuple = schema["type"] == "tuple" and "variadic_item_index" not in schema
    if not fixed_tuple:
        _check_bounded_length(schema, walk, MAX_OUTPUT_ITEMS, "arrays")
    if isinstance(items, list):
        for index, item in enumerate(items):
            _check(item, walk.into(f"[{index}]"))
    else:
        _check(items, walk.into("[]"))


_CHECKS: Final[Mapping[str, Callable[[Mapping[str, Any], _Walk], None]]] = MappingProxyType(
    {
        "definitions": _check_definitions,
        "definition-ref": _check_reference,
        "model": _check_model,
        "model-fields": _check_fields,
        "default": _check_wrapped,
        "nullable": _check_wrapped,
        "function-after": _check_wrapped,
        "union": _check_union,
        "tagged-union": _check_tagged_union,
        "int": _check_integer,
        "float": _check_float,
        "str": _check_string,
        "list": _check_sequence,
        "tuple": _check_sequence,
        "set": _check_sequence,
        "frozenset": _check_sequence,
    }
)
"""How each validator type is checked; types neither here nor in `_LEAVES` are refused."""
