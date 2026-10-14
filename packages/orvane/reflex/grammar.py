"""Phrase templates: a tiny language pack authors write and Orvane parses.

Templates are deliberately not regular expressions: language packs come from third parties, and a
regular expression can take exponential time. A template is a sequence of

- words, each matching one normalised token;
- `(a|b c)`, matching exactly one alternative, and `[a|b c]`, matching one alternative or nothing;
- `{slot}`, capturing a slot of the phrased intent.

Groups do not nest and cannot hold slots. Matching is memoised on (element, position), so its work
is bounded by elements x tokens x alternatives, whatever the template, and every unit of it is
charged to a `WorkBudget`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, TypeAlias, final

from orvane.reflex.budget import STEP_UNITS, WorkBudget
from orvane.reflex.catalog import SLOT_WIDTHS, SlotType
from orvane.reflex.errors import GrammarError
from orvane.reflex.normalize import Tokens, tokenize

MAX_TEMPLATE_CHARS: Final = 160
"""Longest template accepted."""

MAX_ALTERNATIVES: Final = 16
"""Most alternatives one group may offer."""

MAX_ELEMENTS: Final = 24
"""Most words, groups and slots one template may hold."""

Capture: TypeAlias = tuple[str, Tokens]
"""A slot name and the words it captured."""

Reading: TypeAlias = tuple[Capture, ...]
"""One way a template matches an utterance: its captures, in template order."""

_GROUP_CLOSERS: Final = {"[": "]", "(": ")"}
_STRUCTURE: Final = frozenset("[](){}|")


@dataclass(frozen=True, slots=True)
class _Word:
    token: str


@dataclass(frozen=True, slots=True)
class _Group:
    alternatives: tuple[Tokens, ...]
    optional: bool


@dataclass(frozen=True, slots=True)
class _Slot:
    name: str
    slot_type: SlotType

    @property
    def widths(self) -> range:
        low, high = SLOT_WIDTHS[self.slot_type]
        return range(low, high + 1)


_Element: TypeAlias = _Word | _Group | _Slot


@final
@dataclass(frozen=True, slots=True)
class Template:
    """A parsed phrase template. Build one with `parse_template`."""

    _elements: tuple[_Element, ...]

    @property
    def slots(self) -> Mapping[str, SlotType]:
        """The slots the template captures, by name."""
        return MappingProxyType(
            {
                element.name: element.slot_type
                for element in self._elements
                if isinstance(element, _Slot)
            }
        )

    @property
    def is_plain(self) -> bool:
        """Whether the template is only words, with no groups or slots."""
        return all(isinstance(element, _Word) for element in self._elements)

    @property
    def words(self) -> Tokens:
        """The words of a plain template.

        Raises:
            ValueError: If the template has groups or slots.
        """
        if not self.is_plain:
            raise ValueError("only plain templates are just words")
        return tuple(element.token for element in self._elements if isinstance(element, _Word))

    @property
    def required_words(self) -> frozenset[str]:
        """Words every matching utterance contains; a cheap filter before matching."""
        return frozenset(element.token for element in self._elements if isinstance(element, _Word))

    def readings(self, tokens: Tokens, budget: WorkBudget) -> frozenset[Reading]:
        """Return every distinct way the template matches all of `tokens`; empty if none.

        Raises:
            WorkBudgetExceededError: If matching needs more work than `budget` has left.
        """
        return _Matcher(self._elements, tokens, budget).readings()


def parse_template(text: str, slots: Mapping[str, SlotType]) -> Template:
    """Parse `text` as a template for an intent whose slots are `slots`.

    Raises:
        GrammarError: If the template is malformed, too large, can match no words, or does not use
            each of `slots` exactly once. Messages never quote the template.
    """
    if not 1 <= len(text) <= MAX_TEMPLATE_CHARS:
        raise GrammarError(f"templates must be 1 to {MAX_TEMPLATE_CHARS} characters")
    elements = _Parser(text, slots).elements()
    if len(elements) > MAX_ELEMENTS:
        raise GrammarError(f"templates may hold at most {MAX_ELEMENTS} words, groups and slots")
    if not any(_is_required_word(element) for element in elements):
        raise GrammarError("templates need at least one required word")
    return Template(elements)


def _is_required_word(element: _Element) -> bool:
    return isinstance(element, _Word) or (isinstance(element, _Group) and not element.optional)


class _Parser:
    """Single left-to-right pass over a template's text."""

    def __init__(self, text: str, slots: Mapping[str, SlotType]) -> None:
        self._text = text
        self._slots = slots
        self._used: set[str] = set()
        self._elements: list[_Element] = []

    def elements(self) -> tuple[_Element, ...]:
        text = self._text
        start = position = 0
        while position < len(text):
            char = text[position]
            if char in _GROUP_CLOSERS:
                self._words(text[start:position])
                position = self._group(position, _GROUP_CLOSERS[char])
                start = position
            elif char == "{":
                self._words(text[start:position])
                position = self._slot(position)
                start = position
            elif char in _STRUCTURE:
                raise GrammarError("unbalanced brackets or a choice outside a group")
            else:
                position += 1
        self._words(text[start:])
        missing = self._slots.keys() - self._used
        if missing:
            raise GrammarError(f"template does not use the slots {sorted(missing)}")
        return tuple(self._elements)

    def _words(self, segment: str) -> None:
        self._elements.extend(_Word(token) for token in tokenize(segment))

    def _group(self, opening: int, closer: str) -> int:
        end = self._text.find(closer, opening + 1)
        if end < 0:
            raise GrammarError("unbalanced brackets")
        body = self._text[opening + 1 : end]
        if "{" in body or "}" in body:
            raise GrammarError("slots cannot be inside a group")
        if any(char in _STRUCTURE - {"|"} for char in body):
            raise GrammarError("groups cannot nest or interleave")
        choices = body.split("|")
        if len(choices) > MAX_ALTERNATIVES:
            raise GrammarError(f"groups may offer at most {MAX_ALTERNATIVES} alternatives")
        alternatives = tuple(tokenize(choice) for choice in choices)
        if not all(alternatives):
            raise GrammarError("group alternatives cannot be empty")
        self._elements.append(_Group(alternatives, optional=closer == "]"))
        return end + 1

    def _slot(self, opening: int) -> int:
        end = self._text.find("}", opening + 1)
        if end < 0:
            raise GrammarError("unbalanced braces")
        name = self._text[opening + 1 : end]
        slot_type = self._slots.get(name)
        if slot_type is None:
            raise GrammarError("template uses a slot its intent does not take")
        if name in self._used:
            raise GrammarError("template uses a slot twice")
        self._used.add(name)
        self._elements.append(_Slot(name, slot_type))
        return end + 1


class _Matcher:
    """Memoised matching of one template against one token list."""

    def __init__(self, elements: tuple[_Element, ...], tokens: Tokens, budget: WorkBudget) -> None:
        self._elements = elements
        self._tokens = tokens
        self._budget = budget
        self._memo: dict[tuple[int, int], frozenset[Reading]] = {}

    def readings(self) -> frozenset[Reading]:
        return self._from(0, 0)

    def _from(self, index: int, position: int) -> frozenset[Reading]:
        """Readings that match elements `index`.. against tokens `position`.. to the end."""
        key = (index, position)
        known = self._memo.get(key)
        if known is None:
            known = self._compute(index, position)
            self._memo[key] = known
        return known

    def _compute(self, index: int, position: int) -> frozenset[Reading]:
        self._budget.spend(STEP_UNITS)
        if index == len(self._elements):
            return frozenset({()}) if position == len(self._tokens) else frozenset()
        element = self._elements[index]
        if isinstance(element, _Word):
            if self._tokens[position : position + 1] == (element.token,):
                return self._from(index + 1, position + 1)
            return frozenset()
        if isinstance(element, _Group):
            self._budget.spend(STEP_UNITS * len(element.alternatives))
            found: set[Reading] = set()
            if element.optional:
                found |= self._from(index + 1, position)
            for alternative in element.alternatives:
                end = position + len(alternative)
                if self._tokens[position:end] == alternative:
                    found |= self._from(index + 1, end)
            return frozenset(found)
        return self._slot(element, index, position)

    def _slot(self, slot: _Slot, index: int, position: int) -> frozenset[Reading]:
        found: set[Reading] = set()
        for width in slot.widths:
            self._budget.spend(STEP_UNITS)
            end = position + width
            if end > len(self._tokens):
                break
            capture = (slot.name, self._tokens[position:end])
            found.update((capture, *rest) for rest in self._from(index + 1, end))
        return frozenset(found)
