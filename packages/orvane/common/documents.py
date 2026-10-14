"""Strict loading of configuration and manifests: one meaning per document, or an error.

YAML is convenient to write but full of ways to say something other than what a reader sees: a
repeated key silently overrides the first (`risk: 3` then `risk: 0`), merge keys (`<<`) override
silently, and implicit typing turns `2026-10-14` into a date. Manifests also come from third
parties. This loader therefore accepts only documents whose meaning is plain JSON, and refuses
everything else with an error that names the source and line, never the content.

PyYAML's safe loader composes the node graph; the graph is checked (keys, merge keys, nesting
depth, alias expansion) before anything is constructed, then converted into fresh JSON values.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Final

import yaml
from pydantic import JsonValue
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from orvane.common.errors import OrvaneError

MAX_DOCUMENT_CHARS: Final = 1 << 20
"""Largest document accepted; configuration and manifests are small."""

MAX_DEPTH: Final = 64
"""Deepest nesting of lists and mappings accepted."""

MAX_NODES: Final = 100_000
"""Most values a document may expand to, counting each alias use, so aliases cannot bomb memory."""

_STR_TAG: Final = "tag:yaml.org,2002:str"
_MERGE_TAG: Final = "tag:yaml.org,2002:merge"


class DocumentError(OrvaneError):
    """A configuration file or manifest is unreadable, malformed or ambiguous."""


def read_document(path: Path) -> JsonValue:
    """Read and strictly load the document at `path`.

    Raises:
        DocumentError: If the file cannot be read, is not UTF-8, or is refused by
            `load_document`.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise DocumentError(f"{path.name}: not UTF-8 text") from None
    except OSError:
        raise DocumentError(f"{path.name}: cannot be read") from None
    return load_document(text, source=path.name)


def load_document(text: str, *, source: str) -> JsonValue:
    """Load one YAML (or JSON) document whose meaning is plain JSON.

    Args:
        text: The document.
        source: Name used in error messages, such as the file name.

    Raises:
        DocumentError: If the document is empty, too large, malformed, holds several documents,
            nests too deeply, expands to too many values, repeats a key, uses a merge key or a
            non-text key, or holds a value that is not plain JSON.
    """
    if len(text) > MAX_DOCUMENT_CHARS:
        raise DocumentError(f"{source}: larger than {MAX_DOCUMENT_CHARS} characters")
    try:
        value = _construct(text, source)
    except yaml.YAMLError as err:
        # PyYAML messages quote the offending text, so at most the line is kept.
        raise DocumentError(f"{source}: {_line_of(err)}malformed or unsupported YAML") from None
    if value is None:
        raise DocumentError(f"{source}: empty document")
    return _to_json(value, source)


def _construct(text: str, source: str) -> object:
    """Parse, check and construct the single document in `text`; `None` if it has no content.

    Raises:
        yaml.YAMLError: If PyYAML refuses the text; it checks characters when the loader is built.
        DocumentError: If the node graph breaks one of the loader's own rules.
    """
    loader = yaml.SafeLoader(text)
    try:
        node = loader.get_single_node()
        if node is None:
            return None
        _check_graph(node, source)
        return loader.construct_document(node)
    finally:
        loader.dispose()


def _line_of(err: yaml.YAMLError) -> str:
    """Return `line N: ` for errors PyYAML can place, and nothing otherwise."""
    if isinstance(err, yaml.MarkedYAMLError) and err.problem_mark is not None:
        return f"line {err.problem_mark.line + 1}: "
    return ""


def _check_graph(root: Node, source: str) -> None:
    """Refuse ambiguous keys, deep nesting and alias expansion before anything is built."""
    pending: list[tuple[Node, int]] = [(root, 0)]
    visited = 0
    while pending:
        node, depth = pending.pop()
        visited += 1
        if visited > MAX_NODES:
            raise DocumentError(f"{source}: expands to more than {MAX_NODES} values")
        if depth >= MAX_DEPTH:
            raise DocumentError(f"{source}: nested deeper than {MAX_DEPTH} levels")
        if isinstance(node, SequenceNode):
            pending.extend((item, depth + 1) for item in node.value)
        elif isinstance(node, MappingNode):
            _check_keys(node, source)
            pending.extend((value, depth + 1) for _, value in node.value)


def _check_keys(node: MappingNode, source: str) -> None:
    seen: set[str] = set()
    for key, _ in node.value:
        line = key.start_mark.line + 1
        if key.tag == _MERGE_TAG:
            raise DocumentError(f"{source}: line {line}: merge key (<<) is not allowed")
        if not isinstance(key, ScalarNode) or key.tag != _STR_TAG:
            raise DocumentError(f"{source}: line {line}: keys must be text")
        if key.value in seen:
            raise DocumentError(f"{source}: line {line}: duplicate key")
        seen.add(key.value)


def _to_json(value: object, source: str) -> JsonValue:
    """Copy a constructed value into fresh JSON values, refusing anything else.

    `_check_graph` bounds nesting, so this recursion is bounded too.
    """
    if value is None or isinstance(value, str | bool | int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, list):
        return [_to_json(item, source) for item in value]
    if isinstance(value, dict):
        return {str(key): _to_json(item, source) for key, item in value.items()}
    raise DocumentError(f"{source}: holds a value that is not a plain JSON value")
