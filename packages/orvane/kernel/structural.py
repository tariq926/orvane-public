r"""Proof that a metadata schema cannot hold free text (ADR 0004).

An event's `meta` is stored in plaintext and covered by the hash chain, so unlike the payload it
can never be shredded. User content that slipped into it could never be forgotten (AGENTS.md
invariant 4). Metadata schemas are therefore checked when they are registered: every value they
accept must be a number, a boolean, null, a member of a closed set, or a string constrained by an
anchored pattern, and every object key must be declared or pattern-constrained.

A pattern counts only if it must match the whole string: it starts with `^` or `\A`, ends with
`$`, `\z` or `\Z`, has no top-level alternation and does not switch on multi-line mode. Pydantic
patterns search, so an unanchored `[a-z]` would accept any sentence containing a letter.

This is a guard against mistakes, not against a hostile spec author. It reads the JSON schema, so
a schema that claims constraints validation does not apply (`json_schema_extra`,
`WithJsonSchema`) defeats it, as does a permissive pattern such as `^.*$`. Numbers always pass,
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
_MULTILINE_FLAG: Final = re.compile(r"\(\?[a-zA-Z-]*m")


def free_text_location(model: type[BaseModel]) -> str | None:
    """Return where `model` would accept free text, or `None` if it accepts only structure.

    The location is a JSON pointer into the model's JSON schema, such as `#/properties/note`. It
    names part of the schema, never any data.
    """
    schema = model.model_json_schema()
    definitions = schema.get("$defs", {})
    return _Walker(definitions).first_problem(schema, "#")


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
                problem = self.first_problem(member, f"{path}/{key}/{name}")
                if problem is not None:
                    return problem
        extra = node.get("additionalProperties")
        if extra is False:
            return None
        if extra is None and "patternProperties" in node:
            return None
        return f"{path}/additionalProperties"


def is_anchored(pattern: str) -> bool:
    """Return whether `pattern` can only match a whole string, never a part of free text."""
    starts = pattern.startswith(("^", "\\A"))
    ends = (pattern.endswith("$") and not _escaped(pattern, len(pattern) - 1)) or (
        pattern.endswith(("\\z", "\\Z")) and not _escaped(pattern, len(pattern) - 2)
    )
    return (
        starts
        and ends
        and _MULTILINE_FLAG.search(pattern) is None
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
