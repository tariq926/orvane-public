"""Graceful shutdown: signals cancel the main coroutine, its cleanup runs, the exit is clean.

Signals go to a child process, never to the test runner.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
from pathlib import Path

import pytest

from orvane.common.shutdown import SHUTDOWN_SIGNALS, run_until_signalled

PACKAGES = str(Path(__file__).resolve().parents[3] / "packages")
WAIT_S = 10.0

_PROGRAM = """
import asyncio, signal, sys
from orvane.common.shutdown import SHUTDOWN_SIGNALS, run_until_signalled

if "ignore-int" in sys.argv:
    signal.signal(signal.SIGINT, signal.SIG_IGN)

async def main():
    try:
        print("ready", flush=True)
        await asyncio.Event().wait()
    finally:
        print("cleaning", flush=True)
        if "hang" in sys.argv:
            await asyncio.Event().wait()
        print("cleaned", flush=True)

print("stopped by", run_until_signalled(main()).name, flush=True)
"""


async def _start(*flags: str) -> asyncio.subprocess.Process:
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _PROGRAM,
        *flags,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={"PYTHONPATH": PACKAGES},
    )
    assert process.stdout is not None
    async with asyncio.timeout(WAIT_S):
        assert await process.stdout.readline() == b"ready\n"
    return process


async def _finish(process: asyncio.subprocess.Process) -> str:
    async with asyncio.timeout(WAIT_S):
        output, _ = await process.communicate()
    return output.decode()


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
async def test_a_shutdown_signal_runs_cleanup_and_exits_cleanly(signum: signal.Signals) -> None:
    process = await _start()

    process.send_signal(signum)
    output = await _finish(process)

    assert process.returncode == 0
    assert "cleaned" in output
    assert f"stopped by {signum.name}" in output
    assert "Traceback" not in output


async def test_a_second_signal_ends_a_hung_cleanup() -> None:
    process = await _start("hang")
    assert process.stdout is not None
    process.send_signal(signal.SIGTERM)
    async with asyncio.timeout(WAIT_S):
        assert await process.stdout.readline() == b"cleaning\n"

    process.send_signal(signal.SIGTERM)
    output = await _finish(process)

    assert process.returncode == -signal.SIGTERM
    assert "cleaned" not in output


async def test_an_inherited_ignored_sigint_stays_ignored() -> None:
    process = await _start("ignore-int")

    process.send_signal(signal.SIGINT)
    await asyncio.sleep(0.3)
    assert process.returncode is None
    process.send_signal(signal.SIGTERM)
    output = await _finish(process)

    assert "stopped by SIGTERM" in output


def test_a_main_that_returns_reports_no_signal() -> None:
    finished: list[bool] = []

    async def main() -> None:
        finished.append(True)

    assert run_until_signalled(main()) is None
    assert finished == [True]


def test_a_main_that_fails_raises_its_error() -> None:
    async def main() -> None:
        raise LookupError("boom")

    with pytest.raises(LookupError, match="boom"):
        run_until_signalled(main())


def test_a_main_cancelled_without_a_signal_is_not_reported_as_stopped() -> None:
    async def main() -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        run_until_signalled(main())


def test_handlers_are_removed_afterwards() -> None:
    before = {sig: signal.getsignal(sig) for sig in SHUTDOWN_SIGNALS}

    async def main() -> None:
        return None

    run_until_signalled(main())

    assert {sig: signal.getsignal(sig) for sig in before} == before


def test_a_signal_raised_while_main_runs_cancels_it_in_process() -> None:
    cleaned: list[bool] = []

    async def main() -> None:
        try:
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.Event().wait()
        finally:
            cleaned.append(True)

    assert run_until_signalled(main()) is signal.SIGTERM
    assert cleaned == [True]
