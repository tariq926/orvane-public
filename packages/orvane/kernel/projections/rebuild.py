"""Keeping projections in step with the Ledger: rebuild, catch up, follow the bus.

Projection state is only mutated on the event-loop thread, while Ledger reads happen in worker
threads. Code on the loop that reads a projection therefore never sees a half-applied event.

When a `redaction` event arrives, every projection is rebuilt from the start up to that event.
Events whose keys were shredded then come back as `Forgotten`, so anything a projection derived
from them disappears without each projection needing its own purge logic.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Final

from orvane.kernel.bus import EventBus, read_batch
from orvane.kernel.events import REDACTION_EVENT_TYPE, OpenedEvent
from orvane.kernel.ledger import Ledger
from orvane.kernel.projections.base import Projection

DEFAULT_PAGE_SIZE: Final = 256


class ProjectionRunner:
    """Applies Ledger events to a fixed set of projections."""

    def __init__(
        self,
        ledger: Ledger,
        projections: Sequence[Projection],
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> None:
        """Bind projections to a Ledger. Nothing is applied until `rebuild()`.

        Raises:
            ValueError: If `page_size` is not positive.
        """
        if page_size < 1:
            raise ValueError("page_size must be positive")
        self._ledger = ledger
        self._projections = tuple(projections)
        self._page_size = page_size
        self._position = 0

    @property
    def position(self) -> int:
        """Sequence number of the last event applied."""
        return self._position

    async def rebuild(self) -> None:
        """Reset every projection and apply the whole Ledger."""
        self._reset()
        await self.catch_up()

    async def catch_up(self) -> int:
        """Apply every event committed since the last one applied.

        Returns:
            How many events were read and applied.
        """
        applied = 0
        while True:
            batch = await self._read_after(self._position)
            for event in batch:
                await self._apply(event)
            applied += len(batch)
            if len(batch) < self._page_size:
                return applied

    async def follow(self, bus: EventBus) -> None:
        """Apply events as they are committed, until the bus is closed."""
        async for event in bus.subscribe(after_seq=self._position):
            await self._apply(event)

    async def _apply(self, event: OpenedEvent) -> None:
        if event.record.event.type == REDACTION_EVENT_TYPE:
            await self._rebuild_through(event.record.seq)
            return
        for projection in self._projections:
            projection.apply(event)
        self._position = event.record.seq

    async def _rebuild_through(self, last_seq: int) -> None:
        """Reapply events 1..`last_seq`, now seeing forgotten ones as forgotten."""
        self._reset()
        while True:
            batch = await self._read_after(self._position)
            for event in batch:
                if event.record.seq > last_seq:
                    return
                for projection in self._projections:
                    projection.apply(event)
                self._position = event.record.seq
            if len(batch) < self._page_size:
                return

    def _reset(self) -> None:
        for projection in self._projections:
            projection.reset()
        self._position = 0

    async def _read_after(self, after_seq: int) -> list[OpenedEvent]:
        return await asyncio.to_thread(read_batch, self._ledger, after_seq, self._page_size)
