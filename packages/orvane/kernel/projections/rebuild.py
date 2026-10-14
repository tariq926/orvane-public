"""Keeping projections in step with the Ledger: rebuild, catch up, follow the bus.

Each projection lives in a `View`. A rebuild fills fresh instances off to the side and swaps them
into every view at once, so code reading `view.current` always sees complete state at one position.
Projection state is only touched on the event-loop thread; Ledger reads happen in worker threads.

When a `redaction` event arrives, every view is cleared at once and then rebuilt. Events whose keys
were shredded come back as `Forgotten`, so anything derived from them disappears without each
projection needing its own purge logic, and nothing forgotten stays readable while the rebuild
runs. If applying fails or a rebuild is interrupted, every view is cleared rather than left partly
built or holding data that is being forgotten.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Sequence
from typing import Final, Generic, TypeVar

from orvane.common.log import get_logger
from orvane.kernel.bus import EventBus, read_batch
from orvane.kernel.errors import ProjectionError, ProjectionFailedError, ProjectionsHaltedError
from orvane.kernel.events import REDACTION_EVENT_TYPE, OpenedEvent
from orvane.kernel.ledger import Ledger
from orvane.kernel.projections.base import Projection

DEFAULT_PAGE_SIZE: Final = 256

P_co = TypeVar("P_co", bound=Projection, covariant=True)

_log = get_logger(__name__)


class View(Generic[P_co]):
    """The current instance of one projection; rebuilds replace it.

    Read `current` each time it is needed and do not keep the instance across an `await`: a kept
    instance goes stale, and after a forget it may still hold the forgotten data.
    """

    def __init__(self, factory: Callable[[], P_co]) -> None:
        """Start with an empty instance from `factory`, which must build an empty projection."""
        self._factory = factory
        self._current = factory()
        self._claimed = False

    @property
    def current(self) -> P_co:
        """The projection as of the runner's position."""
        return self._current

    def _claim(self) -> None:
        """Bind this view to one runner; two runners would apply every event twice."""
        if self._claimed:
            raise ValueError("a view belongs to exactly one runner")
        self._claimed = True

    def _stage(self) -> tuple[Projection, Callable[[], None]]:
        """Return a fresh instance to fill, and a function that makes it current."""
        fresh = self._factory()

        def publish() -> None:
            self._current = fresh

        return fresh, publish

    def _clear(self) -> None:
        self._current = self._factory()


class ProjectionRunner:
    """Applies Ledger events to a fixed set of views, one operation at a time."""

    def __init__(
        self,
        ledger: Ledger,
        views: Sequence[View[Projection]],
        *,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> None:
        """Bind views to a Ledger. Nothing is applied until `rebuild()`, `catch_up()` or `follow()`.

        Raises:
            ValueError: If `page_size` is not positive, or a view is given twice or already
                belongs to another runner.
        """
        if page_size < 1:
            raise ValueError("page_size must be positive")
        for view in views:
            view._claim()
        self._ledger = ledger
        self._views = tuple(views)
        self._page_size = page_size
        self._position = 0
        self._halted = False
        self._lock = asyncio.Lock()
        self._moved = asyncio.Event()

    @property
    def position(self) -> int:
        """Sequence number of the last event reflected in every view."""
        return self._position

    async def wait_until_applied(self, seq: int) -> None:
        """Return once every view reflects the event at `seq`, for read-your-writes.

        Something else must be applying events, usually `follow`; this only waits.

        Raises:
            ProjectionsHaltedError: If following stopped or a projection failed before `seq` was
                reached, so the wait could never finish.
        """
        while self._position < seq:
            if self._halted:
                raise ProjectionsHaltedError(f"projections stopped before seq {seq}")
            await self._moved.wait()

    async def rebuild(self) -> None:
        """Rebuild every view from the whole Ledger, then swap the results in together.

        Raises:
            ProjectionFailedError: If a projection raised; every view is then empty.
        """
        async with self._lock:
            await self._guarded(self._rebuild())

    async def catch_up(self) -> None:
        """Apply every event committed since the last one applied.

        Raises:
            ProjectionFailedError: If a projection raised; every view is then empty.
        """
        async with self._lock:
            await self._guarded(self._catch_up())

    async def follow(self, bus: EventBus) -> None:
        """Catch up whenever the bus hears of a commit, until the bus is closed.

        The bus is only a wake-up signal and the runner reads events itself, so following can be
        mixed freely with `rebuild()` and `catch_up()`. When following ends for any reason,
        pending `wait_until_applied` calls are released with `ProjectionsHaltedError`.

        Raises:
            ProjectionFailedError: If a projection raised; every view is then empty.
        """
        self._halted = False
        try:
            while not bus.closed:
                await self.catch_up()
                await bus.wait_beyond(self._position)
        finally:
            self._halt()

    async def _guarded(self, operation: Awaitable[None]) -> None:
        try:
            await operation
        except ProjectionError:
            self._clear()
            self._halt()
            raise

    async def _catch_up(self) -> None:
        generation = self._ledger.forget_generation
        while True:
            batch = await self._read(self._position)
            for event in batch:
                if event.record.seq <= self._position:
                    continue  # Already covered by a rebuild earlier in this batch.
                if event.record.event.type == REDACTION_EVENT_TYPE:
                    self._clear()
                    await self._rebuild()
                    continue
                self._apply(event)
            if len(batch) < self._page_size:
                if self._ledger.forget_generation == generation:
                    return
                # A forget committed while reading; its redaction is past what was read.
                generation = self._ledger.forget_generation

    def _apply(self, event: OpenedEvent) -> None:
        _apply_all((view.current for view in self._views), event)
        self._move_to(event.record.seq)

    async def _rebuild(self) -> None:
        """Rebuild into fresh instances; clear and restart if keys were shredded while reading.

        A forget that commits mid-rebuild may come after pages that were already read with their
        plaintext, and its `redaction` would then be applied like any other event. Comparing the
        Ledger's forget generation catches that case. The views being replaced may hold the same
        data, so they are cleared before restarting. Under a continuous stream of forgets the
        views therefore stay empty, which is safe, and the rebuild completes once forgets pause.
        """
        try:
            while True:
                generation = self._ledger.forget_generation
                staged = [view._stage() for view in self._views]
                position = await self._fill([fresh for fresh, _ in staged])
                if self._ledger.forget_generation == generation:
                    break
                self._clear()
                _log.info("projection.rebuild_restarted")
        except BaseException:
            self._clear()
            raise
        for _, publish in staged:
            publish()
        self._move_to(position)

    async def _fill(self, projections: list[Projection]) -> int:
        """Apply the whole Ledger to `projections` and return the last sequence number applied."""
        position = 0
        while True:
            batch = await self._read(position)
            for event in batch:
                _apply_all(projections, event)
                position = event.record.seq
            if len(batch) < self._page_size:
                return position

    def _clear(self) -> None:
        for view in self._views:
            view._clear()
        self._move_to(0)

    def _halt(self) -> None:
        """Mark that nothing applies events any more and release `wait_until_applied` callers."""
        self._halted = True
        self._wake()

    def _move_to(self, position: int) -> None:
        self._position = position
        self._wake()

    def _wake(self) -> None:
        """Wake `wait_until_applied` callers so they re-check the position and halt flag."""
        moved, self._moved = self._moved, asyncio.Event()
        moved.set()

    async def _read(self, after_seq: int) -> list[OpenedEvent]:
        return await asyncio.to_thread(read_batch, self._ledger, after_seq, self._page_size)


def _apply_all(projections: Iterable[Projection], event: OpenedEvent) -> None:
    for projection in projections:
        try:
            projection.apply(event)
        except Exception as err:  # noqa: BLE001
            # Any bug in any projection must become one typed error that clears every view, so
            # the catch is deliberately broad. The original exception may quote event content,
            # so it is logged by type only and not chained (AGENTS.md invariant 6).
            name = type(projection).__name__
            _log.error(
                "projection.apply_failed",
                projection=name,
                seq=event.record.seq,
                error=type(err).__name__,
            )
            raise ProjectionFailedError(event.record.seq, name) from None
