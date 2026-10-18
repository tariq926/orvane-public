"""Keep the list of installed apps current, so a newly installed app can be opened by name.

Every `APP_REFRESH_S` the catalog checks its folders' modification times and rescans only if one
changed. The check reads the file system, so it runs in a worker thread, never on the event loop.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Final, Protocol

from orvane.common.log import get_logger

APP_REFRESH_S: Final = 30.0
"""Often enough that an app installed a moment ago opens by voice; the check is a few `stat`s."""

_log = get_logger(__name__)

Sleep = Callable[[float], Awaitable[None]]


class Refreshable(Protocol):
    """The part of `AppCatalog` this loop uses."""

    def refresh(self) -> bool:
        """Rescan if anything changed; return whether it did. Blocking."""
        ...


async def keep_apps_current(
    catalog: Refreshable,
    *,
    interval_s: float = APP_REFRESH_S,
    sleep: Sleep = asyncio.sleep,
) -> None:
    """Refresh `catalog` every `interval_s` until cancelled; a failed rescan waits for the next.

    Raises:
        asyncio.CancelledError: When the daemon stops.
    """
    while True:
        await sleep(interval_s)
        failure: str | None = None
        changed = False
        try:
            changed = await asyncio.to_thread(catalog.refresh)
        except OSError as err:
            failure = type(err).__name__
        if failure is not None:
            # The error's text names a path; only its kind is logged.
            _log.warning("apps.refresh_failed", reason=failure)
        elif changed:
            _log.info("apps.refreshed")
