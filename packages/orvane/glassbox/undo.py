"""The undo manager's state: which actions can still be reversed, derived from the Ledger alone.

`UndoProjection` folds `action.executed` events from every session into a stack of entries,
newest last (ADR 0019):

- A public tool's run adds an entry, with or without an undo. An entry without one is kept, so
  "undo that" can say the latest action cannot be undone instead of reversing an older one.
- A compensating run removes the entry its `caused_by` names. Compensations written before
  `caused_by` was set remove the latest entry that has an undo, as the Phase 1 journal did.

Being a projection, it is rebuilt from scratch after a forget, so a forgotten action, whose undo
can no longer be decrypted, can never be run. `UndoHistory` keeps it current for the gateway.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Final, final

from pydantic import JsonValue

from orvane.action.event_types import (
    ACTION_EXECUTED_EVENT_TYPE,
    ActionExecutedMeta,
    ActionExecutedPayload,
    InvocationRecord,
)
from orvane.action.types import Args, ToolInvocation
from orvane.glassbox.public_tools import PUBLIC_TOOLS
from orvane.kernel.events import EventId, OpenedEvent, Revealed
from orvane.kernel.ledger import Ledger
from orvane.kernel.projections.rebuild import ProjectionRunner, View
from orvane.kernel.risk import Reversibility

MAX_UNDO_ENTRIES: Final = 1024
"""Actions older than this many public runs remain in the Ledger but are no longer undoable."""


@dataclass(frozen=True, slots=True)
class UndoEntry:
    """One action that has not been reversed.

    Attributes:
        action: The `action.executed` event id, by which it can be undone.
        tool: The tool that ran.
        reversibility: Its declared class.
        args: What it was asked to do, for listing to the user.
        undo: Its compensating invocation, or None when it has none.
        commit: For an action waiting in the Outbox, what finishes it; None otherwise.
    """

    action: EventId
    tool: str
    reversibility: Reversibility
    args: Args
    undo: ToolInvocation | None
    commit: ToolInvocation | None = None

    @property
    def held(self) -> bool:
        """Whether it is waiting in the Outbox for its countdown to end."""
        return self.commit is not None


@final
class UndoProjection:
    """The actions that can still be reversed, in the order they ran."""

    def __init__(
        self,
        *,
        public_tools: frozenset[str] = PUBLIC_TOOLS,
        max_entries: int = MAX_UNDO_ENTRIES,
    ) -> None:
        """Start empty.

        Args:
            public_tools: The tools a user can invoke, and so undo.
            max_entries: How many entries to keep; the oldest are dropped beyond it.

        Raises:
            ValueError: `max_entries` is less than one.
        """
        if max_entries < 1:
            raise ValueError("the undo stack must hold at least one entry")
        self._public = public_tools
        self._max = max_entries
        self._entries: list[UndoEntry] = []

    def apply(self, event: OpenedEvent) -> None:
        """Fold one event in; anything but a readable `action.executed` is ignored."""
        sealed = event.record.event
        if sealed.type != ACTION_EXECUTED_EVENT_TYPE or not isinstance(event.content, Revealed):
            return
        meta = ActionExecutedMeta.model_validate(dict(sealed.meta))
        if meta.compensating:
            self._reverse(sealed.caused_by)
            return
        if meta.commits:
            self._commit(sealed.caused_by)
            return
        if meta.tool not in self._public:
            return
        payload = ActionExecutedPayload.model_validate(event.content.payload)
        args: Args = dict(payload.args) if isinstance(payload.args, dict) else {}
        self._entries.append(
            UndoEntry(
                action=sealed.id,
                tool=meta.tool,
                reversibility=meta.reversibility,
                args=args,
                undo=_invocation(event.content.undo),
                commit=_from_record(payload.commit),
            )
        )
        if len(self._entries) > self._max:
            del self._entries[0]

    def latest(self) -> UndoEntry | None:
        """Return the most recent action not yet reversed, or None when there is none."""
        return self._entries[-1] if self._entries else None

    def find(self, action: str) -> UndoEntry | None:
        """Return the entry for the action with event id `action`, or None if it is not here."""
        for entry in reversed(self._entries):
            if entry.action == action:
                return entry
        return None

    def entries(self) -> tuple[UndoEntry, ...]:
        """Return every entry, most recent first."""
        return tuple(reversed(self._entries))

    def _commit(self, action: EventId | None) -> None:
        """A held action finished: it stays as the latest action, but can never be undone now."""
        for index, entry in enumerate(self._entries):
            if entry.action == action:
                self._entries[index] = replace(
                    entry, reversibility=Reversibility.IRREVERSIBLE, undo=None, commit=None
                )
                return

    def _reverse(self, action: EventId | None) -> None:
        if action is not None:
            self._entries = [entry for entry in self._entries if entry.action != action]
            return
        for index in range(len(self._entries) - 1, -1, -1):
            if self._entries[index].undo is not None:
                del self._entries[index]
                return


def _invocation(raw: JsonValue) -> ToolInvocation | None:
    """Decode a stored invocation record; the Ledger validated its shape when it was appended."""
    return None if raw is None else _from_record(InvocationRecord.model_validate(raw))


def _from_record(record: InvocationRecord | None) -> ToolInvocation | None:
    if record is None:
        return None
    args: Args = dict(record.args) if isinstance(record.args, dict) else {}
    return ToolInvocation(record.tool, args)


@final
class UndoHistory:
    """The undo stack of one Ledger, brought up to date whenever it is read."""

    def __init__(
        self,
        ledger: Ledger,
        *,
        projection: Callable[[], UndoProjection] = UndoProjection,
    ) -> None:
        """Follow `ledger` with a fresh view of its own; nothing is read until `current`."""
        self._ledger = ledger
        self._view: View[UndoProjection] = View(projection)
        self._runner = ProjectionRunner(ledger, [self._view])

    @property
    def ledger(self) -> Ledger:
        """The Ledger the stack is read from, for reading the records behind an entry."""
        return self._ledger

    async def current(self) -> UndoProjection:
        """Apply every event committed since the last read, then return the stack.

        Catching up also clears and rebuilds the stack after a forget, so a forgotten action is
        gone before this returns. Do not keep the result across an `await`.

        Raises:
            ProjectionFailedError: The Ledger held an event the projection could not fold.
        """
        await self._runner.catch_up()
        return self._view.current
