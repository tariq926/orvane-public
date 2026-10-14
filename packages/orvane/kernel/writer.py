"""Attributed event writers: components append events only under their own principal.

A component is handed an `EventWriter` bound to its actor and never sees the Ledger or the bus. It
supplies `EventDraft`s, which have no actor, and the writer stamps its own. This makes attribution a
property of how a component is wired rather than of what it writes.

The guarantee holds against untrusted principals because they run out of process and receive a
writer from the daemon for their authenticated identity; code inside the daemon process is trusted
by definition (ADR 0005).
"""

from __future__ import annotations

from contextlib import suppress
from typing import Final, Protocol

from pydantic import TypeAdapter, ValidationError

from orvane.kernel.events import Actor, EventDraft, LedgerRecord, NewEvent

_ACTOR: Final = TypeAdapter(Actor)


class EventSink(Protocol):
    """Where attributed events go. `EventBus` is the production implementation."""

    async def append(self, event: NewEvent) -> LedgerRecord:
        """Durably append `event` and return its record."""
        ...


class EventWriter:
    """Appends events to a sink on behalf of one principal."""

    __slots__ = ("_actor", "_sink")

    def __init__(self, sink: EventSink, *, actor: str) -> None:
        """Bind a writer to `actor`.

        Args:
            sink: Where events are appended.
            actor: The principal every event from this writer is attributed to.

        Raises:
            ValueError: If `actor` is not a valid actor. Refused here rather than at the first
                append, so a miswired component fails when it is built.
        """
        validated: str | None = None
        with suppress(ValidationError):
            validated = _ACTOR.validate_python(actor, strict=True)
        if validated is None:
            raise ValueError("not a valid actor")
        self._actor: Final = validated
        self._sink: Final = sink

    @property
    def actor(self) -> str:
        """The principal this writer attributes events to."""
        return self._actor

    async def append(self, draft: EventDraft) -> LedgerRecord:
        """Append `draft` as an event caused by this writer's actor.

        Raises:
            Whatever the sink raises; for the Ledger, see `Ledger.append`.
        """
        return await self._sink.append(draft.attributed_to(self._actor))
