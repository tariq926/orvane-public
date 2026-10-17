"""The polkit adapter: the system password dialog as the second factor, where it is installed."""

from __future__ import annotations

import asyncio
import subprocess  # nosec B404 - only CompletedProcess, for the fake runner
from collections.abc import Sequence
from pathlib import Path

import pytest

from orvane.glassbox.approvals import ApprovalCard, Factor
from orvane.kernel.risk import Reversibility, RiskTier
from orvane_daemon.polkit import (
    POLICY_ACTION,
    PolkitAuthenticator,
    ProcessIdentity,
    own_identity,
    polkit_installed,
)

CARD = ApprovalCard(
    approval="apr_1",
    tool="files.delete",
    risk=RiskTier.DESTRUCTIVE,
    reversibility=Reversibility.DELAYABLE,
    summary="Delete ~/a.txt for good",
    consequence="It waits 10 seconds in the Outbox, where undo cancels it.",
    factor=Factor.SYSTEM,
    expires_in_s=120,
)
ME = ProcessIdentity(pid=4242, start_time=987654, uid=1000)


class _Process:
    def __init__(self, code: int, *, hangs: bool = False) -> None:
        self.code = code
        self.hangs = hangs
        self.killed = False

    async def wait(self) -> int:
        if self.hangs and not self.killed:
            await asyncio.Event().wait()
        return self.code

    def kill(self) -> None:
        self.killed = True


class _Spawn:
    def __init__(self, process: _Process) -> None:
        self.process = process
        self.argv: tuple[str, ...] = ()

    async def __call__(self, *argv: str, **_options: object) -> _Process:
        self.argv = argv
        return self.process


async def test_the_dialog_is_asked_for_this_very_process_without_details() -> None:
    spawn = _Spawn(_Process(0))

    assert await PolkitAuthenticator("/usr/bin/pkcheck", ME, spawn=spawn).authenticate(
        CARD, timeout_s=5
    )
    assert spawn.argv == (
        "/usr/bin/pkcheck",
        "--action-id",
        POLICY_ACTION,
        "--process",
        "4242,987654,1000",
        "--allow-user-interaction",
    )


@pytest.mark.parametrize("code", [1, 2, 3, 126, 127])
async def test_anything_but_authorized_is_a_no(code: int) -> None:
    authenticator = PolkitAuthenticator("pkcheck", ME, spawn=_Spawn(_Process(code)))

    assert not await authenticator.authenticate(CARD, timeout_s=5)


async def test_a_dialog_left_open_past_the_approval_is_a_no_and_is_closed() -> None:
    process = _Process(0, hangs=True)
    authenticator = PolkitAuthenticator("pkcheck", ME, spawn=_Spawn(process))

    assert not await authenticator.authenticate(CARD, timeout_s=0.01)
    assert process.killed


async def test_a_pkcheck_that_cannot_start_is_a_no() -> None:
    async def broken(*_argv: str, **_options: object) -> _Process:
        raise FileNotFoundError("pkcheck")

    assert not await PolkitAuthenticator("pkcheck", ME, spawn=broken).authenticate(
        CARD, timeout_s=5
    )


def test_this_process_is_identified_by_pid_start_time_and_uid(tmp_path: Path) -> None:
    stat = "4242 (orvane (daemon) x) S 1 " + " ".join(["0"] * 17) + " 987654 0 0\n"
    (tmp_path / "self").mkdir()
    (tmp_path / "self" / "stat").write_text(stat)

    assert own_identity(proc=tmp_path, uid=1000) == ME


def _runner(code: int) -> object:
    def run(argv: Sequence[str], **_options: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(list(argv), code)

    return run


def test_polkit_counts_as_installed_only_with_both_tools_and_the_policy() -> None:
    def which(name: str) -> str | None:
        return f"/usr/bin/{name}"

    assert polkit_installed(which=which, run=_runner(0)) == "/usr/bin/pkcheck"
    assert polkit_installed(which=which, run=_runner(1)) is None
    assert polkit_installed(which=lambda _name: None, run=_runner(0)) is None
