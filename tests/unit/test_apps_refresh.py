"""The daemon keeps its list of installed apps current, off the event loop."""

from __future__ import annotations

import asyncio
import logging
import threading

import pytest

from orvane_daemon.apps_refresh import keep_apps_current


class _Catalog:
    def __init__(self, *results: bool | OSError) -> None:
        self.results = list(results)
        self.threads: list[str] = []

    def refresh(self) -> bool:
        self.threads.append(threading.current_thread().name)
        result = self.results.pop(0)
        if isinstance(result, OSError):
            raise result
        return result


class _Sleeps:
    """Lets the loop run a given number of times, then stops it."""

    def __init__(self, times: int) -> None:
        self.left = times
        self.asked: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.asked.append(seconds)
        if self.left == 0:
            raise asyncio.CancelledError
        self.left -= 1


async def test_it_rescans_in_a_worker_thread_every_interval(
    caplog: pytest.LogCaptureFixture,
) -> None:
    catalog = _Catalog(False, True)

    with caplog.at_level(logging.INFO), pytest.raises(asyncio.CancelledError):
        await keep_apps_current(catalog, interval_s=7.0, sleep=_Sleeps(2))

    assert len(catalog.threads) == 2
    assert threading.main_thread().name not in catalog.threads
    assert caplog.text.count("apps.refreshed") == 1


async def test_a_failed_rescan_is_logged_and_the_next_one_still_runs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    catalog = _Catalog(PermissionError("a folder"), True)

    with caplog.at_level(logging.INFO), pytest.raises(asyncio.CancelledError):
        await keep_apps_current(catalog, interval_s=1.0, sleep=_Sleeps(2))

    assert "apps.refresh_failed" in caplog.text
    assert "a folder" not in caplog.text
    assert caplog.text.count("apps.refreshed") == 1
