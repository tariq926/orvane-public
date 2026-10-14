"""Strict loading of configuration and manifests: one meaning per document, or an error.

YAML is convenient to write but full of ways to say something other than what a reader sees: a
repeated key silently overrides the first (`risk: 3` then `risk: 0`), merge keys (`<<`) override
silently, and implicit typing differs between YAML versions (`0755` is 493 in YAML 1.1, `no` is
false, `2026-10-14` is a date). Manifests also come from third parties. This loader therefore
accepts only documents whose meaning is plain JSON, and refuses everything else with an error that
names the source and line, never the content.

PyYAML only reads, parses and composes the node graph, with nesting and size bounded as it goes.
Orvane then builds JSON values from the graph itself: PyYAML's constructors, which create dates,
sets and arbitrary tagged objects, are never used. Plain scalars are typed as in JSON (`true`,
`false`, `null`, JSON numbers); any other plain scalar that YAML 1.1 or 1.2 would read as something
other than text is refused and must be quoted. Explicit tags are refused.

JSON is accepted with its JSON meaning, except for what YAML reads differently or forbids, which
is refused rather than reinterpreted: tabs outside strings (indentation), raw U+0085, U+2028 and
U+2029 (line breaks), and raw DEL, C1 controls, U+FFFE and U+FFFF (escape them instead).
"""

from __future__ import annotations

import math
import os
import re
import stat
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Final, Protocol

from pydantic import JsonValue
from yaml import YAMLError
from yaml.composer import Composer
from yaml.error import MarkedYAMLError
from yaml.events import CollectionStartEvent, ScalarEvent
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode
from yaml.parser import Parser
from yaml.reader import Reader
from yaml.resolver import BaseResolver, Resolver
from yaml.scanner import Scanner

from orvane.common.errors import OrvaneError

MAX_DOCUMENT_CHARS: Final = 128 << 10
"""Largest document accepted; configuration and manifests are small."""

MAX_DEPTH: Final = 64
"""Most lists and mappings that may enclose one another."""

MAX_NODES: Final = 10_000
"""Most keys and values a document may hold, counting every use of an alias, so aliases cannot
bomb."""

MAX_EXPANDED_CHARS: Final = 4 * MAX_DOCUMENT_CHARS
"""Most text a document may expand to through aliases, counting keys and values."""

_MAX_FILE_BYTES: Final = 4 * MAX_DOCUMENT_CHARS
"""UTF-8 needs at most four bytes per character, so a larger file is too long whatever it holds."""

_INT64: Final = range(-(1 << 63), 1 << 63)
_MAX_INT_CHARS: Final = len(str(_INT64.start))
_PLAIN_TAG: Final = "tag:orvane,2026:plain"
"""Marks a plain (unquoted, untagged) scalar, which Orvane types itself."""

_JSON_INT: Final = re.compile(r"-?(?:0|[1-9][0-9]*)")
_JSON_FLOAT: Final = re.compile(
    r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+(?:[eE][-+]?[0-9]+)?|[eE][-+]?[0-9]+)"
)
_OTHER_NON_TEXT: Final = re.compile(
    r"[-+]?(?:0o[0-7]+|0x[0-9a-fA-F]+|[0-9]+"
    r"|(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?|\.(?:inf|Inf|INF))"
    r"|\.(?:nan|NaN|NAN)|true|True|TRUE|false|False|FALSE|null|Null|NULL|~|[yYnN]"
)
"""Plain scalars the YAML 1.2 core schema reads as numbers, booleans or null, and the YAML 1.1
booleans `y` and `n`, which PyYAML reads as text but other YAML 1.1 readers do not."""

_YAML_1_1_RESOLVERS: Final = MappingProxyType(
    {first: tuple(rules) for first, rules in Resolver.yaml_implicit_resolvers.items()}
)
"""PyYAML's YAML 1.1 implicit typing rules by first character, copied at import so later
registrations elsewhere in the process cannot change how Orvane reads documents."""

_SURROGATE: Final = re.compile("[\ud800-\udfff]")
_YAML_ONLY_LINE_BREAK: Final = re.compile("[\x85\u2028\u2029]")
"""Line breaks to YAML but ordinary characters to JSON, which YAML would fold inside strings."""
_AMBIGUOUS_PLAIN: Final = "plain value is not text in some YAML versions; quote it"


class DocumentError(OrvaneError):
    """A configuration file or manifest is unreadable, malformed or ambiguous."""


def read_document(path: Path) -> JsonValue:
    """Read and strictly load the document at `path`.

    Blocking file I/O: async callers should run it in a worker thread.

    Raises:
        DocumentError: If the file is not a regular file, cannot be read, is too large or not
            UTF-8, or is refused by `load_document`.
    """
    data = _read_bounded(path)
    text: str | None = None
    with suppress(UnicodeDecodeError):
        text = data.decode("utf-8")
    if text is None:
        raise DocumentError(f"{path.name}: not UTF-8 text")
    return load_document(text, source=path.name)


def _read_bounded(path: Path) -> bytes:
    """Read at most `_MAX_FILE_BYTES` from a regular file.

    Opening without blocking and checking the file type first means a FIFO or device is refused
    instead of hanging or streaming forever. Errors are raised after the `suppress` blocks so
    that none chains an `OSError`, whose message quotes the full path.
    """
    fd: int | None = None
    with suppress(OSError):
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    if fd is None:
        raise DocumentError(f"{path.name}: cannot be read")
    mode: int | None = None
    data: bytes | None = None
    try:
        with suppress(OSError):
            mode = os.fstat(fd).st_mode
            if stat.S_ISREG(mode):
                data = _read_at_most(fd, _MAX_FILE_BYTES + 1)
    finally:
        os.close(fd)
    if mode is not None and not stat.S_ISREG(mode):
        raise DocumentError(f"{path.name}: not a regular file")
    if data is None:
        raise DocumentError(f"{path.name}: cannot be read")
    if len(data) > _MAX_FILE_BYTES:
        raise DocumentError(f"{path.name}: larger than {MAX_DOCUMENT_CHARS} characters")
    return data


def _read_at_most(fd: int, limit: int) -> bytes:
    """Read until end of file or `limit` bytes, whichever comes first."""
    chunks: list[bytes] = []
    remaining = limit
    while remaining > 0:
        chunk = os.read(fd, remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def load_document(text: str, *, source: str) -> JsonValue:
    """Load one YAML (or JSON) document whose meaning is plain JSON.

    Args:
        text: The document.
        source: Name used in error messages, such as the file name.

    Raises:
        DocumentError: If the document is empty, too large, malformed, holds several documents,
            nests or expands too far, repeats a key, uses a non-text key, an explicit tag, a
            plain value that YAML versions read differently, or a number out of range.
    """
    if len(text) > MAX_DOCUMENT_CHARS:
        raise DocumentError(f"{source}: larger than {MAX_DOCUMENT_CHARS} characters")
    if _YAML_ONLY_LINE_BREAK.search(text) is not None:
        raise DocumentError(f"{source}: contains a character YAML reads as a line break")
    # PyYAML errors quote the offending text, so only their line is kept, and the refusal is
    # raised outside the `except` block so that it does not chain them.
    composed: _Composed | None = None
    line = ""
    try:
        composed = _compose(text, source)
    except YAMLError as err:
        line = _line_of(err)
    if composed is None:
        raise DocumentError(f"{source}: {line}malformed or unsupported YAML")
    if composed.root is None:
        raise DocumentError(f"{source}: empty document")
    value = _Builder(source, composed.child_marks).build(composed.root, depth=0)
    if value is None:
        raise DocumentError(f"{source}: empty document")
    return value


@dataclass(frozen=True, slots=True)
class _Composed:
    """A composed document and where each mapping's children were written.

    Attributes:
        root: The root node, or `None` for a document with no content.
        child_marks: For each mapping, by identity, the positions of its keys and values in
            order. An alias resolves to its anchor's node, which carries the anchor's position, so
            this is the only record of where an aliased key was used.
    """

    root: Node | None
    child_marks: Mapping[int, Sequence[_Mark | None]]


def _compose(text: str, source: str) -> _Composed:
    """Compose the single document in `text` into a node graph.

    Raises:
        YAMLError: If PyYAML refuses the text; it checks characters when the reader is built.
        DocumentError: If the document has a tag, nests too deeply or holds too many values.
    """
    composer = _BoundedComposer(text, source)
    try:
        return _Composed(composer.get_single_node(), composer.child_marks)
    finally:
        composer.dispose()


def _line_of(err: YAMLError) -> str:
    """Return `line N: ` for errors PyYAML can place, and nothing otherwise."""
    return _at(err.problem_mark) if isinstance(err, MarkedYAMLError) else ""


class _Mark(Protocol):
    """A position in the document; PyYAML's marks count lines from zero."""

    @property
    def line(self) -> int: ...


def _at(mark: _Mark | None) -> str:
    """Return `line N: ` for a known position, and nothing otherwise."""
    return "" if mark is None else f"line {mark.line + 1}: "


class _BoundedComposer(Reader, Scanner, Parser, Composer, BaseResolver):
    """PyYAML's reader, scanner, parser and composer, bounded and with no implicit typing.

    PyYAML composes recursively, so nesting is bounded here, before a deep document can exhaust
    the stack, and values are counted as they are composed, so an oversized one stops early.
    """

    def __init__(self, text: str, source: str) -> None:
        Reader.__init__(self, text)
        Scanner.__init__(self)
        Parser.__init__(self)
        Composer.__init__(self)
        BaseResolver.__init__(self)
        self._source: Final = source
        self._depth = 0
        self._composed = 0
        self.child_marks: dict[int, list[_Mark | None]] = {}

    def resolve(self, kind: type[Node], _value: str | None, implicit: tuple[bool, bool]) -> str:
        """Tag plain scalars for `_Builder` to type, and everything else with its default tag."""
        if kind is ScalarNode:
            return _PLAIN_TAG if implicit[0] else self.DEFAULT_SCALAR_TAG
        if kind is SequenceNode:
            return self.DEFAULT_SEQUENCE_TAG
        return self.DEFAULT_MAPPING_TAG

    def compose_node(self, parent: Node | None, index: int) -> Node | None:
        """Compose one node, refusing tags, excess nesting or size before descending into it."""
        self._refuse_explicit_tag()
        self._count()
        if isinstance(parent, MappingNode):
            self.child_marks.setdefault(id(parent), []).append(self.current_event.start_mark)
        if not self.check_event(CollectionStartEvent):
            return super().compose_node(parent, index)
        if self._depth == MAX_DEPTH:
            raise DocumentError(f"{self._source}: nests deeper than {MAX_DEPTH} levels")
        self._depth += 1
        try:
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1

    def _refuse_explicit_tag(self) -> None:
        """Refuse any tag, including the non-specific `!`, which PyYAML types like a plain value.

        `check_event` loads the next event into `current_event` without consuming it.
        """
        self.check_event()
        event = self.current_event
        if isinstance(event, ScalarEvent | CollectionStartEvent) and event.tag is not None:
            where = _at(event.start_mark)
            raise DocumentError(f"{self._source}: {where}explicit tags are not allowed")

    def _count(self) -> None:
        self._composed += 1
        if self._composed > MAX_NODES:
            raise DocumentError(f"{self._source}: holds more than {MAX_NODES} values")


@dataclass
class _Builder:
    """Builds fresh JSON values from a composed graph, expanding aliases within budget.

    Each alias use is built again, so values never share structure, and every use counts against
    the value and text budgets.
    """

    source: str
    child_marks: Mapping[int, Sequence[_Mark | None]]
    values: int = field(default=0, init=False)
    chars: int = field(default=0, init=False)
    building: set[int] = field(default_factory=set, init=False)
    """Collections on the current path, by identity, to catch an alias inside its own value."""

    def build(self, node: Node, *, depth: int) -> JsonValue:
        """Return `node` as a JSON value.

        Raises:
            DocumentError: If the node breaks one of the loader's rules.
        """
        self.values += 1
        if self.values > MAX_NODES:
            raise DocumentError(f"{self.source}: expands to more than {MAX_NODES} values")
        if isinstance(node, ScalarNode):
            return self._scalar(node)
        if id(node) in self.building:
            raise self._error(node.start_mark, "an alias refers to a value that contains it")
        if depth == MAX_DEPTH:
            raise DocumentError(f"{self.source}: nests deeper than {MAX_DEPTH} levels")
        self.building.add(id(node))
        try:
            if isinstance(node, MappingNode):
                return self._mapping(node, depth)
            return self._sequence(node, depth)
        finally:
            self.building.discard(id(node))

    def _sequence(self, node: Node, depth: int) -> JsonValue:
        return [self.build(item, depth=depth + 1) for item in node.value]

    def _mapping(self, node: MappingNode, depth: int) -> JsonValue:
        built: dict[str, JsonValue] = {}
        key_marks = self.child_marks.get(id(node), ())[::2]
        for (key_node, value_node), key_mark in zip(node.value, key_marks, strict=True):
            key = self.build(key_node, depth=depth + 1)
            if not isinstance(key, str):
                raise self._error(key_mark, "keys must be text")
            if key in built:
                raise self._error(key_mark, "duplicate key")
            built[key] = self.build(value_node, depth=depth + 1)
        return built

    def _scalar(self, node: ScalarNode) -> JsonValue:
        text: str = node.value
        self.chars += len(text)
        if self.chars > MAX_EXPANDED_CHARS:
            raise DocumentError(
                f"{self.source}: expands to more than {MAX_EXPANDED_CHARS} characters"
            )
        if node.tag == _PLAIN_TAG:
            return self._plain(node, text)
        return self._quoted(node, text)

    def _quoted(self, node: ScalarNode, text: str) -> str:
        r"""Return quoted text, joining surrogate pairs written as escapes.

        JSON writes characters beyond the Basic Multilingual Plane as escaped surrogate pairs
        (`"\ud83d\ude00"`), which PyYAML leaves as two separate code points. A surrogate with
        no partner is not text at all and is refused.
        """
        if _SURROGATE.search(text) is None:
            return text
        with suppress(UnicodeDecodeError):
            return text.encode("utf-16", "surrogatepass").decode("utf-16")
        raise self._error(node.start_mark, "text is not valid Unicode")

    def _plain(self, node: ScalarNode, text: str) -> JsonValue:
        """Type a plain scalar as JSON would, refusing text other YAML readers would not see."""
        if text in ("", "null", "~"):
            return None
        if text in ("true", "false"):
            return text == "true"
        if _JSON_INT.fullmatch(text):
            # Checked by length first, so a huge literal is never converted.
            if len(text) > _MAX_INT_CHARS or int(text) not in _INT64:
                raise self._error(node.start_mark, "integer out of the 64-bit range")
            return int(text)
        if _JSON_FLOAT.fullmatch(text):
            number = float(text)
            if not math.isfinite(number):
                raise self._error(node.start_mark, "number out of range")
            return number
        if _yaml_1_1_reads_as_text(text) and not _OTHER_NON_TEXT.fullmatch(text):
            return text
        raise self._error(node.start_mark, _AMBIGUOUS_PLAIN)

    def _error(self, mark: _Mark | None, problem: str) -> DocumentError:
        return DocumentError(f"{self.source}: {_at(mark)}{problem}")


def _yaml_1_1_reads_as_text(text: str) -> bool:
    """Whether PyYAML's YAML 1.1 implicit typing would load `text` as a string."""
    candidates = (*_YAML_1_1_RESOLVERS.get(text[:1], ()), *_YAML_1_1_RESOLVERS.get(None, ()))
    return not any(regexp.match(text) for _, regexp in candidates)
