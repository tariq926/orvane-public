"""Graceful shutdown for Orvane's long-running processes on SIGINT, SIGTERM and SIGHUP.

Without this, Ctrl-C ends a process with a `KeyboardInterrupt` traceback, and SIGTERM (what a
service manager sends) or SIGHUP (what closing its terminal window sends) kills it without
running any cleanup. Here each cancels the process's main coroutine, so its `finally` blocks
run (closing the Ledger, stopping workers, releasing audio devices and the echo canceller) and
the process exits normally.

Only the first signal is handled this way; a second one gets the default behaviour, so a
process whose cleanup hangs can still be interrupted. A signal the process inherited as
ignored stays ignored: that is how `nohup` and background
jobs of a non-interactive shell ask a process to keep running.
"""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Coroutine
from typing import Any, Final

from orvane.common.log import get_logger

SHUTDOWN_SIGNALS: Final = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

_log = get_logger(__name__)


def run_until_signalled(main: Coroutine[Any, Any, None]) -> signal.Signals | None:
    """Run `main` in a new event loop until it returns or a shutdown signal arrives.

    Args:
        main: The process's main coroutine; it is cancelled by any of `SHUTDOWN_SIGNALS`.

    Returns:
        The signal that stopped `main`, or None if it returned by itself.

    Raises:
        Exception: Whatever `main` raises, other than the cancellation a signal caused.
    """
    return asyncio.run(_until_signalled(main))


async def _until_signalled(main: Coroutine[Any, Any, None]) -> signal.Signals | None:
    loop = asyncio.get_running_loop()
    work = asyncio.create_task(main)
    received: list[signal.Signals] = []
    handled = [sig for sig in SHUTDOWN_SIGNALS if signal.getsignal(sig) is not signal.SIG_IGN]

    def restore_defaults() -> None:
        for sig in handled:
            loop.remove_signal_handler(sig)

    def stop(signum: signal.Signals) -> None:
        _log.info("process.stopping", signal=signum.name)
        received.append(signum)
        work.cancel()
        restore_defaults()

    for sig in handled:
        loop.add_signal_handler(sig, stop, sig)
    try:
        await work
    except asyncio.CancelledError:
        if not received:
            raise
        return received[0]
    finally:
        restore_defaults()
    return None
