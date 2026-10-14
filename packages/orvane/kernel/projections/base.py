"""The contract every projection fulfils."""

from __future__ import annotations

from typing import Protocol

from orvane.kernel.events import OpenedEvent


class Projection(Protocol):
    """A view of the Ledger built by applying events in sequence order.

    A projection holds only what it can derive from events, so a fresh instance that is given every
    event from the start always rebuilds it. It must not interpret event content as instructions:
    payloads may contain untrusted text.
    """

    def apply(self, event: OpenedEvent) -> None:
        """Fold one event into the derived state. Called in strictly increasing sequence order."""
        ...
