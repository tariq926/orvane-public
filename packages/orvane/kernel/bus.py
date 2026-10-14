"""The event bus: async delivery of committed Ledger events (blueprint U1).

The bus keeps no queue of events. It only tracks the Ledger's head and wakes subscribers when it
moves; each `Subscription` then reads the events after its own position from the Ledger. Nothing
can overflow or be dropped, order is always the chain order, and a subscriber that is slow,
restarted or late catches up simply by starting from an earlier position.

Ledger reads run in worker threads (`asyncio.to_thread`) so the event loop never blocks.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from itertools import islice
from typing import Final

from orvane.common.log import get_logger
from orvane.kernel.events import LedgerRecord, NewEvent, OpenedEvent, SessionId
from orvane.kernel.ledger import Ledger

DEFAULT_BATCH_SIZE: Final = 256

_log = get_logger(__name__)


def read_batch(ledger: Ledger, after_seq: int, limit: int) -> list[OpenedEvent]:
    """Read up to `limit` events after `after_seq`. Blocking; call from a worker thread."""
    return list(islice(ledger.iter_events(after_seq=after_seq), limit))


class EventBus:
    """Wakes async subscribers whenever the Ledger commits new events.

    Create it on the event loop that will consume it. It hears every commit, whichever thread or
    code path made it (appends, forgetting, retention), through a Ledger commit listener.
    """

    def __init__(self, ledger: Ledger, *, batch_size: int = DEFAULT_BATCH_SIZE) -> None:
        """Start listening to `ledger`.

        Args:
            ledger: The Ledger to follow.
            batch_size: Events each subscription reads per round trip.

        Raises:
            RuntimeError: If called outside a running event loop.
            ValueError: If `batch_size` is not positive.
        """
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        self._loop = asyncio.get_running_loop()
        self._ledger = ledger
        self._batch_size = batch_size
        self._head = ledger.head_seq()
        self._waiters: set[asyncio.Future[None]] = set()
        self._closed = False
        ledger.add_commit_listener(self._on_commit)

    @property
    def head_seq(self) -> int:
        """The newest sequence number the bus has heard of."""
        return self._head

    @property
    def closed(self) -> bool:
        """Whether `close()` has been called."""
        return self._closed

    async def append(self, event: NewEvent) -> LedgerRecord:
        """Append `event` without blocking the event loop. Subscribers are woken by the commit."""
        return await asyncio.to_thread(self._ledger.append, event)

    def subscribe(self, *, after_seq: int = 0, session: SessionId | None = None) -> Subscription:
        """Return an async iterator over events after `after_seq`, then live ones.

        Args:
            after_seq: Deliver only events with a greater sequence number.
            session: Deliver only events of this session.
        """
        return Subscription(self, after_seq=after_seq, session=session)

    def close(self) -> None:
        """Stop listening and end every subscription once its buffered events are delivered."""
        if self._closed:
            return
        self._closed = True
        self._ledger.remove_commit_listener(self._on_commit)
        self._wake_all()

    async def wait_beyond(self, seq: int) -> None:
        """Return once the head is past `seq` or the bus is closed. Cancellation-safe."""
        while self._head <= seq and not self._closed:
            waiter: asyncio.Future[None] = self._loop.create_future()
            self._waiters.add(waiter)
            try:
                await waiter
            finally:
                self._waiters.discard(waiter)

    async def read_after(self, after_seq: int) -> list[OpenedEvent]:
        """Read the next batch of events after `after_seq` in a worker thread."""
        return await asyncio.to_thread(read_batch, self._ledger, after_seq, self._batch_size)

    def _on_commit(self, head_seq: int) -> None:
        """Commit listener; runs on whichever thread committed."""
        try:
            self._loop.call_soon_threadsafe(self._advance, head_seq)
        except RuntimeError:
            # The loop has shut down, so nobody is left to wake.
            _log.debug("bus.loop_closed")

    def _advance(self, head_seq: int) -> None:
        if head_seq > self._head:
            self._head = head_seq
            self._wake_all()

    def _wake_all(self) -> None:
        for waiter in self._waiters:
            if not waiter.done():
                waiter.set_result(None)


class Subscription(AsyncIterator[OpenedEvent]):
    """Events from one position onwards, in order, each delivered exactly once.

    The position advances over every event read, including ones filtered out by session, so the
    subscription never re-reads or waits on events it has already passed.
    """

    def __init__(self, bus: EventBus, *, after_seq: int, session: SessionId | None) -> None:
        """Start after `after_seq`; see `EventBus.subscribe`."""
        self._bus = bus
        self._position = after_seq
        self._session = session
        self._pending: deque[OpenedEvent] = deque()

    @property
    def position(self) -> int:
        """Sequence number of the last event read from the Ledger."""
        return self._position

    def __aiter__(self) -> Subscription:
        """Return this subscription."""
        return self

    async def __anext__(self) -> OpenedEvent:
        """Return the next matching event, waiting for one if necessary.

        Raises:
            StopAsyncIteration: When the bus is closed and nothing is buffered.
        """
        while not self._pending:
            if self._bus.closed:
                raise StopAsyncIteration
            batch = await self._bus.read_after(self._position)
            if not batch:
                await self._bus.wait_beyond(self._position)
                continue
            self._position = batch[-1].record.seq
            self._pending.extend(e for e in batch if self._matches(e))
        return self._pending.popleft()

    def _matches(self, event: OpenedEvent) -> bool:
        return self._session is None or event.record.event.session == self._session
