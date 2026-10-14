"""Retention on a timer: shred keys when their data-class lifetime ends (blueprint U1).

The Ledger never reveals expired data, but nothing *happens* at the moment a key expires: no event
is written, so projections and subscribers do not hear about it. `RetentionKeeper` closes that gap
by calling `enforce_retention` when the next key is due, which records a `redaction` that every
projection reacts to.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Final, NoReturn

from orvane.common.clock import Clock
from orvane.kernel.ledger import Ledger

Sleep = Callable[[float], Awaitable[None]]
"""Waits the given number of seconds. `asyncio.sleep` in production; a fake in tests."""

DEFAULT_MAX_WAIT: Final = timedelta(minutes=1)


class RetentionKeeper:
    """Enforces retention whenever a key is due, and at least every `max_wait`."""

    def __init__(
        self,
        ledger: Ledger,
        clock: Clock,
        *,
        max_wait: timedelta = DEFAULT_MAX_WAIT,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        """Bind to a Ledger.

        Args:
            ledger: The Ledger to enforce retention on.
            clock: The same clock the Ledger uses.
            max_wait: Longest pause between passes. Keys created after a pass can expire before
                the earliest key known at that pass, and the clock can jump, so this bounds how
                long expired data can linger in projections.
            sleep: How to wait between passes.

        Raises:
            ValueError: If `max_wait` is not positive.
        """
        if max_wait <= timedelta(0):
            raise ValueError("max_wait must be positive")
        self._ledger = ledger
        self._clock = clock
        self._max_wait = max_wait
        self._sleep = sleep

    async def run(self) -> NoReturn:
        """Enforce retention forever. Cancel the task to stop it."""
        while True:
            delay = await self.enforce()
            await self._sleep(delay.total_seconds())

    async def enforce(self) -> timedelta:
        """Enforce retention now.

        Returns:
            How long to wait before the next pass.
        """
        await asyncio.to_thread(self._ledger.enforce_retention)
        next_expiry = await asyncio.to_thread(self._ledger.next_key_expiry)
        if next_expiry is None:
            return self._max_wait
        return max(timedelta(0), min(next_expiry - self._clock.now(), self._max_wait))
