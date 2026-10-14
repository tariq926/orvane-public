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
from orvane.kernel.errors import (
    LedgerStorageError,
    ProjectionError,
    ProjectionFailedError,
    ProjectionsHaltedError,
)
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

    @property
    def claimed(self) -> bool:
        """Whether a runner owns this view. Two owners would apply every event twice."""
        return self._claimed

    def _claim(self) -> None:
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
        """Bind views to a Ledger. Nothing is applied until asked to rebuild, catch up or follow.

        Raises:
            ValueError: If `page_size` is not positive, or a view is given twice or already
                belongs to another runner.
        """
        if page_size < 1:
            raise ValueError("page_size must be positive")
        if len({id(view) for view in views}) != len(views) or any(v.claimed for v in views):
            raise ValueError("a view belongs to exactly one runner")
        for view in views:
            view._claim()
        self._ledger = ledger
        self._views = tuple(views)
        self._page_size = page_size
        self._position = 0
        self._seen_generation = 0
        self._followers = 0
        self._lock = asyncio.Lock()
        self._moved = asyncio.Event()

    @property
    def position(self) -> int:
        """Sequence number of the last event reflected in every view."""
        return self._position

    async def wait_until_applied(self, seq: int) -> None:
        """Return once every view reflects the event at `seq`, for read-your-writes.

        It only waits; `follow` does the applying. It can wait as long as a rebuild takes, which
        is longer while forgets keep arriving.

        Raises:
            ProjectionsHaltedError: If no `follow` is running, or the last one stops, before `seq`
                is reached, because the wait could then never finish.
        """
        while self._position < seq:
            if not self._followers:
                raise ProjectionsHaltedError(f"nothing is following the ledger to reach seq {seq}")
            await self._moved.wait()

    async def rebuild(self) -> None:
        """Rebuild every view from the whole Ledger, then swap the results in together.

        Raises:
            ProjectionFailedError: If a projection raised; every view is then empty.
        """
        async with self._lock:
            await self._clear_on_failure(self._rebuild())

    async def catch_up(self) -> None:
        """Apply every event committed since the last one applied.

        Raises:
            ProjectionFailedError: If a projection raised; every view is then empty.
        """
        async with self._lock:
            await self._clear_on_failure(self._catch_up())

    def start_following(self, bus: EventBus) -> asyncio.Task[None]:
        """Start a task that catches up whenever the bus hears of a commit.

        The follower counts as running from this call, not from when the task is first
        scheduled, so a `wait_until_applied` issued right after it cannot fail spuriously. The
        bus is only a wake-up signal and the runner reads events itself, so following can be
        mixed freely with `rebuild()` and `catch_up()`. When the last follower ends for any reason,
        pending `wait_until_applied` calls are released with `ProjectionsHaltedError`.

        Returns:
            The task. It ends when the bus is closed or it is cancelled, and fails with
            `ProjectionFailedError` if a projection raised (every view is then empty). The caller
            owns it and must await or supervise it.
        """
        task = asyncio.get_running_loop().create_task(self._follow(bus))
        self._followers += 1
        task.add_done_callback(self._follower_done)
        return task

    async def _follow(self, bus: EventBus) -> None:
        while not bus.closed:
            await self.catch_up()
            await self._wait_for_work(bus)

    async def _wait_for_work(self, bus: EventBus) -> None:
        """Wait for a commit past the position, or for the position to move by other means.

        A failed or cancelled standalone `rebuild()` clears the views back to position 0 without
        any commit; waking on that too means the follower refills them at once instead of leaving
        them empty until the next unrelated commit.
        """
        committed = asyncio.ensure_future(bus.wait_beyond(self._position))
        moved = asyncio.ensure_future(self._moved.wait())
        try:
            await asyncio.wait({committed, moved}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            committed.cancel()
            moved.cancel()

    def _follower_done(self, _task: asyncio.Task[None]) -> None:
        self._followers -= 1
        self._wake()

    async def _clear_on_failure(self, operation: Awaitable[None]) -> None:
        try:
            await operation
        except ProjectionError:
            self._clear()
            raise

    async def _catch_up(self) -> None:
        while True:
            if self._ledger.forget_generation != self._seen_generation:
                # Keys were shredded in this process since the views were read: clear them at
                # once, before any I/O, then rebuild.
                self._clear()
                await self._rebuild()
            batch = await self._read(self._position)
            for event in batch:
                if event.record.seq <= self._position:
                    continue  # Already covered by a rebuild earlier in this batch.
                if event.record.event.type == REDACTION_EVENT_TYPE:
                    # Forgotten by another process, which this process's generation cannot see.
                    self._clear()
                    await self._rebuild()
                    continue
                self._apply(event)
            if len(batch) < self._page_size and (
                self._ledger.forget_generation == self._seen_generation
            ):
                return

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

        Retention is enforced before each attempt, so keys that are already due are shredded
        up front rather than by the fill's own reads, which would force a restart every time.
        """
        try:
            while True:
                await self._enforce_retention_if_possible()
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
        self._seen_generation = generation
        self._move_to(position)

    async def _enforce_retention_if_possible(self) -> None:
        """Shred due keys before a fill; skipped if the database refuses the write.

        Only an optimization: if it is skipped, the fill's own reads shred due keys and the
        generation check still keeps the rebuild safe. A read-side rebuild must not fail just
        because another process holds the write lock.
        """
        try:
            await asyncio.to_thread(self._ledger.enforce_retention)
        except LedgerStorageError:
            _log.warning("projection.retention_skipped")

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

    def _move_to(self, position: int) -> None:
        self._position = position
        self._wake()

    def _wake(self) -> None:
        """Wake `wait_until_applied` callers so they re-check the position and followers."""
        moved, self._moved = self._moved, asyncio.Event()
        moved.set()

    async def _read(self, after_seq: int) -> list[OpenedEvent]:
        return await asyncio.to_thread(read_batch, self._ledger, after_seq, self._page_size)


def _apply_all(projections: Iterable[Projection], event: OpenedEvent) -> None:
    for projection in projections:
        failure: str | None = None
        try:
            projection.apply(event)
        except Exception as err:  # noqa: BLE001
            # Any bug in any projection must become one typed error that clears every view, so
            # the catch is deliberately broad. The original exception may quote event content,
            # so it is logged by type only and the error is raised outside this block so that it
            # does not chain it (AGENTS.md invariant 6).
            failure = type(err).__name__
        if failure is not None:
            name = type(projection).__name__
            _log.error(
                "projection.apply_failed", projection=name, seq=event.record.seq, error=failure
            )
            raise ProjectionFailedError(event.record.seq, name)
