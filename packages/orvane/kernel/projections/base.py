"""The contract every projection fulfils."""

from __future__ import annotations

from typing import Protocol

from orvane.kernel.events import OpenedEvent


class Projection(Protocol):
    """A view of the Ledger built by applying events in sequence order.

    A projection holds only what it can derive from events, so it can always be rebuilt by
    `reset()` followed by applying every event from the start. It must not interpret event content
    as instructions: payloads may contain untrusted text.
    """

    def reset(self) -> None:
        """Discard all derived state."""
        ...

    def apply(self, event: OpenedEvent) -> None:
        """Fold one event into the derived state. Called in strictly increasing sequence order."""
        ...
