"""Retention on a timer: shred keys when their data-class lifetime ends (blueprint U1).

The Ledger never reveals expired data, but nothing *happens* at the moment a key expires: no event
is written, so projections and subscribers do not hear about it. `RetentionKeeper` closes that gap
by calling `enforce_retention` when the next key is due, which records a `redaction` that every
projection reacts to. The daemon starts and supervises it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Final, Protocol

from orvane.common.log import get_logger
from orvane.kernel.errors import LedgerClosedError, LedgerStorageError
from orvane.kernel.shred import RedactionReceipt

Sleep = Callable[[float], Awaitable[None]]
"""Waits the given number of seconds. `asyncio.sleep` in production; a fake in tests."""

DEFAULT_MAX_WAIT: Final = timedelta(minutes=1)

MIN_WAIT: Final = timedelta(seconds=1)
"""Shortest pause between passes, so a key that stays due can never make the keeper spin."""

_log = get_logger(__name__)


class RetentionTarget(Protocol):
    """What the keeper needs from the Ledger."""

    def enforce_retention(self) -> RedactionReceipt:
        """Shred every key whose lifetime has ended."""
        ...

    def time_until_next_expiry(self) -> timedelta | None:
        """Return how long until the next key expires, or `None` if none ever will."""
        ...


class RetentionKeeper:
    """Enforces retention whenever a key is due, and at least every `max_wait`."""

    def __init__(
        self,
        ledger: RetentionTarget,
        *,
        max_wait: timedelta = DEFAULT_MAX_WAIT,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        """Bind to a Ledger.

        Args:
            ledger: The Ledger to enforce retention on.
            max_wait: Longest pause between passes. Keys created after a pass can expire before
                the earliest key known at that pass, and the clock can jump, so this bounds how
                long expired data can linger in projections.
            sleep: How to wait between passes.

        Raises:
            ValueError: If `max_wait` is shorter than `MIN_WAIT`.
        """
        if max_wait < MIN_WAIT:
            raise ValueError("max_wait must be at least MIN_WAIT")
        self._ledger = ledger
        self._max_wait = max_wait
        self._sleep = sleep

    async def run(self) -> None:
        """Enforce retention until the Ledger is closed or the task is cancelled.

        A storage failure (for example a busy database) is logged and retried after `max_wait`
        instead of ending the loop, so expiry keeps reaching projections.
        """
        while True:
            try:
                delay = await self.enforce()
            except LedgerClosedError:
                _log.info("retention.stopped")
                return
            except LedgerStorageError:
                _log.warning("retention.enforce_failed")
                delay = self._max_wait
            await self._sleep(delay.total_seconds())

    async def enforce(self) -> timedelta:
        """Enforce retention now.

        Returns:
            How long to wait before the next pass.
        """
        await asyncio.to_thread(self._ledger.enforce_retention)
        until_next = await asyncio.to_thread(self._ledger.time_until_next_expiry)
        if until_next is None:
            return self._max_wait
        return max(MIN_WAIT, min(until_next, self._max_wait))
