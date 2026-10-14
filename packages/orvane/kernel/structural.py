r"""Proof that a metadata schema cannot hold free text (ADR 0004).

An event's `meta` is stored in plaintext and covered by the hash chain, so unlike the payload it
can never be shredded. User content that slipped into it could never be forgotten (AGENTS.md
invariant 4). Metadata schemas are therefore checked when they are registered: every value they
accept must be a number, a boolean, null, a member of a closed set, or a string constrained by an
anchored pattern, and every object key must be declared or pattern-constrained.

A pattern, for a value or an object key, counts only if it must match the whole string: it
starts with `^` or `\A`, ends with `$` or `\z`, has no top-level alternation and switches on
neither multi-line nor verbose mode. Pydantic patterns search, so an unanchored `[a-z]` would
accept any sentence containing a letter. Patterns are read with the semantics of Pydantic's
default Rust regex engine.

Wrap and plain validators, and fields that skip validation, are refused too, because they can
accept a value without running the schema at all. Before-validators are allowed: their result
still goes through the schema, and the registry refuses any event a schema accepts only by
changing it.

This is a guard against mistakes, not against a hostile spec author. Shapes and patterns are read
from the JSON schema and validators from the core schema, so a JSON schema that claims constraints
validation does not apply (`json_schema_extra`, `WithJsonSchema`) defeats it, as does a
permissive pattern such as `^.*$`. Numbers always pass,
yet can still carry identifiers such as phone numbers; keeping those out of meta is the spec
author's responsibility.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Final

from pydantic import BaseModel

_SCALAR_TYPES: Final = frozenset({"integer", "number", "boolean", "null"})
_COMBINATORS: Final = ("anyOf", "oneOf", "allOf")
_REF_PREFIX: Final = "#/$defs/"
_MODE_FLAGS: Final = re.compile(r"\(\?[a-zA-Z-]*[mx]")
"""Inline flags that defeat anchoring: multi-line moves `^` and `$` to every line, and verbose
mode turns `#` into a comment that can hide alternation from the scanner."""
_BYPASSING_VALIDATORS: Final = frozenset({"function-wrap", "function-plain", "any"})
"""Core schema kinds that can accept a value without checking it. `any` is how Pydantic validates
`SkipValidation` fields, whose JSON schema still shows the skipped constraint."""

VALIDATOR_LOCATION_PREFIX: Final = "validator:"
"""Prefix of locations that name a validator rather than part of the JSON schema."""


def free_text_location(model: type[BaseModel]) -> str | None:
    """Return where `model` would accept free text, or `None` if it accepts only structure.

    The location is a JSON pointer into the model's JSON schema, such as `#/properties/note`, or
    `validator:function-wrap` for a validator that could skip the schema. It names part of the
    schema, never any data.
    """
    schema = model.model_json_schema()
    problem = _Walker(schema.get("$defs", {})).first_problem(schema, "#")
    if problem is not None:
        return problem
    bypass = _bypassing_validator(model.__pydantic_core_schema__)
    return None if bypass is None else f"{VALIDATOR_LOCATION_PREFIX}{bypass}"


class _Walker:
    """Walks a JSON schema produced by Pydantic, following `$ref`s once each."""

    def __init__(self, definitions: Mapping[str, object]) -> None:
        self._definitions = definitions
        self._visited: set[str] = set()

    def first_problem(self, node: object, path: str) -> str | None:
        if not isinstance(node, Mapping):
            return path
        if "enum" in node or "const" in node:
            return None
        if "$ref" in node:
            return self._follow(node["$ref"], path)
        combined = [key for key in _COMBINATORS if key in node]
        if combined:
            return self._first_in_branches(node, combined, path)
        return self._typed_problem(node, path)

    def _typed_problem(self, node: Mapping[str, object], path: str) -> str | None:
        kind = node.get("type")
        if kind in _SCALAR_TYPES:
            return None
        if kind == "string":
            pattern = node.get("pattern")
            return None if isinstance(pattern, str) and is_anchored(pattern) else path
        if kind == "array":
            return self._array_problem(node, path)
        if kind == "object":
            return self._object_problem(node, path)
        return path

    def _follow(self, ref: object, path: str) -> str | None:
        if not isinstance(ref, str) or not ref.startswith(_REF_PREFIX):
            return path
        name = ref.removeprefix(_REF_PREFIX)
        if name in self._visited:
            return None
        self._visited.add(name)
        return self.first_problem(self._definitions.get(name), f"#/$defs/{name}")

    def _first_in_branches(
        self, node: Mapping[str, object], keys: Sequence[str], path: str
    ) -> str | None:
        for key in keys:
            branches = node[key]
            if not isinstance(branches, Sequence):
                return f"{path}/{key}"
            for index, branch in enumerate(branches):
                problem = self.first_problem(branch, f"{path}/{key}/{index}")
                if problem is not None:
                    return problem
        return None

    def _array_problem(self, node: Mapping[str, object], path: str) -> str | None:
        prefix = node.get("prefixItems", ())
        if not isinstance(prefix, Sequence):
            return f"{path}/prefixItems"
        for index, item in enumerate(prefix):
            problem = self.first_problem(item, f"{path}/prefixItems/{index}")
            if problem is not None:
                return problem
        if "items" in node:
            return self.first_problem(node["items"], f"{path}/items")
        # Without `items`, only a length cap keeps elements beyond `prefixItems` from being any
        # value; Pydantic emits one for fixed-length tuples.
        if node.get("maxItems") == len(prefix):
            return None
        return f"{path}/items"

    def _object_problem(self, node: Mapping[str, object], path: str) -> str | None:
        for key in ("properties", "patternProperties"):
            members = node.get(key, {})
            if not isinstance(members, Mapping):
                return f"{path}/{key}"
            for name, member in members.items():
                if key == "patternProperties" and not is_anchored(name):
                    return f"{path}/{key}/{name}"
                problem = self.first_problem(member, f"{path}/{key}/{name}")
                if problem is not None:
                    return problem
        extra = node.get("additionalProperties")
        if extra is False:
            return None
        if extra is None and "patternProperties" in node:
            return None
        return f"{path}/additionalProperties"


def _bypassing_validator(core_schema: object) -> str | None:
    """Return the kind of the first validator in a Pydantic core schema that can skip validation.

    Serializers are not searched: they cannot widen what validation accepts, and the registry
    refuses any event whose dumped form differs from what was offered.
    """
    pending: list[object] = [core_schema]
    while pending:
        node = pending.pop()
        if isinstance(node, Mapping):
            kind = node.get("type")
            # Only schema nodes have a string `type`; a mapping of field names does not, so a field
            # that happens to be named `type` or `serialization` is still searched.
            is_schema = isinstance(kind, str)
            if is_schema and kind in _BYPASSING_VALIDATORS:
                return str(kind)
            pending.extend(
                value for key, value in node.items() if not (is_schema and key == "serialization")
            )
        elif isinstance(node, list | tuple):
            pending.extend(node)
    return None


def is_anchored(pattern: str) -> bool:
    """Return whether `pattern` can only match a whole string, never a part of free text."""
    starts = pattern.startswith(("^", "\\A"))
    ends = (pattern.endswith("$") and not _escaped(pattern, len(pattern) - 1)) or (
        pattern.endswith("\\z") and not _escaped(pattern, len(pattern) - 2)
    )
    return (
        starts
        and ends
        and _MODE_FLAGS.search(pattern) is None
        and not _has_top_level_alternation(pattern)
    )


def _escaped(pattern: str, index: int) -> bool:
    """Return whether the character at `index` is escaped by an odd run of backslashes."""
    backslashes = len(pattern[:index]) - len(pattern[:index].rstrip("\\"))
    return backslashes % 2 == 1


def _has_top_level_alternation(pattern: str) -> bool:
    """Return whether `|` splits the whole pattern, as in `^a|b$`, where `b$` is unanchored."""
    depth = 0
    index = 0
    in_class = False
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            index += 2
            continue
        if in_class:
            in_class = char != "]"
        elif char == "[":
            in_class = True
            # A `]` right after `[` or `[^` is a literal, not the end of the class.
            index += 1
            if pattern[index : index + 1] == "^":
                index += 1
            if pattern[index : index + 1] == "]":
                index += 1
            continue
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "|" and depth == 0:
            return True
        index += 1
    return False
