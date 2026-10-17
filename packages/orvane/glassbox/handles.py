"""Handles: opaque names the planner uses for values it must never read (U7, ADR 0029).

The planner sees `$h1` and a label Orvane wrote ("summary of a web page"), never the value, so text
an attacker wrote cannot steer it. The plan interpreter resolves a handle only where the flow
policy lets its value go. A store lives for one request; its numbering starts again each time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Final, TypeGuard, final

from orvane.glassbox.errors import HandleError, UnknownHandleError
from orvane.kernel.taint import SOURCE_WORDS, Source

MAX_HANDLES: Final = 256
MAX_LABEL_CHARS: Final = 80
_HANDLE: Final = re.compile(r"\$h[1-9][0-9]{0,2}")
_LABEL: Final = re.compile(r"[a-z0-9 ,.'()\-]+")

HandleValue = str | int | float | bool
"""What a handle may stand for: a scalar, as quarantine outputs' fields are."""


def is_handle(value: object) -> TypeGuard[str]:
    """Whether `value` is exactly one handle reference, such as `$h1`."""
    return isinstance(value, str) and _HANDLE.fullmatch(value) is not None


def mentions_handle(text: str) -> bool:
    """Whether `text` contains a handle reference anywhere."""
    return _HANDLE.search(text) is not None


HANDLE_REFERENCE: Final = _HANDLE
"""Finds handle references in text, for showing a reply's handles to the user."""


@dataclass(frozen=True, slots=True)
class Handled:
    """The value behind a handle, with where it came from and what the planner was told.

    Attributes:
        value: The value itself; it is never shown in a representation.
        sources: Where it came from; never empty.
        label: Orvane's own description of it, which is all the planner sees.
        origin: Where it was found, such as a page's host, to tell the user; never shown to the
            planner, since a redirect can choose it.
    """

    value: HandleValue = field(repr=False)
    sources: frozenset[Source]
    label: str
    origin: str | None = field(default=None, repr=False)


@final
class HandleStore:
    """The handles of one request, numbered from `$h1`."""

    def __init__(self) -> None:
        """Start empty."""
        self._values: dict[str, Handled] = {}

    def __repr__(self) -> str:
        """Name the handles only."""
        return f"HandleStore({sorted(self._values)})"

    def __len__(self) -> int:
        """How many handles this request has."""
        return len(self._values)

    def put(
        self,
        value: HandleValue,
        *,
        sources: frozenset[Source],
        label: str,
        origin: str | None = None,
    ) -> str:
        """Keep `value` and return its handle.

        Args:
            value: The value, from outside the trust boundary or otherwise kept from the planner.
            sources: Where it came from.
            label: What the planner is told it is: lowercase plain words written by Orvane,
                at most `MAX_LABEL_CHARS`, never naming a handle.
            origin: Where it was found, for the user only.

        Raises:
            ValueError: The label is malformed, or no source is given.
            HandleError: The request already has `MAX_HANDLES` handles.
        """
        if not sources:
            raise ValueError("a handle's value must say what source it came from")
        if len(label) > MAX_LABEL_CHARS or _LABEL.fullmatch(label) is None:
            raise ValueError("a handle label is short plain text written by Orvane")
        if len(self._values) >= MAX_HANDLES:
            raise HandleError("this request already has as many handles as it may")
        ref = f"$h{len(self._values) + 1}"
        self._values[ref] = Handled(value, frozenset(sources), label, origin)
        return ref

    def resolve(self, ref: str) -> Handled:
        """Return what `ref` stands for.

        Raises:
            UnknownHandleError: This request has no such handle.
        """
        handled = self._values.get(ref)
        if handled is None:
            raise UnknownHandleError("that handle was not given in this request")
        return handled

    def describe(self) -> tuple[str, ...]:
        """What the planner may know of each handle: its name, label and where it came from."""
        return tuple(
            f"{ref}: {handled.label} (from {_words(handled.sources)})"
            for ref, handled in self._values.items()
        )


def _words(sources: frozenset[Source]) -> str:
    return " and ".join(sorted({SOURCE_WORDS[source] for source in sources}))
