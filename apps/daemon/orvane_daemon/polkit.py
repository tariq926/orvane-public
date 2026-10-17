"""The system password, through polkit, as the second factor for tier 3 and R3 approvals.

When the Orvane policy (`packaging/polkit/org.orvane.approve.policy`) is installed, granting such
an approval shows the desktop's own polkit password dialog, which nothing that can ask Orvane for
an action can see into or type into. The policy allows only an active local session and never
keeps the authorization, so every approval asks again (ADR 0025).

`pkcheck` checks this daemon process itself, named by pid, start time and uid so the check cannot
be redirected to a recycled pid. It is never given details: polkit accepts those only from
trusted callers, and the card stays on Orvane's own screen.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess  # nosec B404 - fixed argv to pkaction and pkcheck; never a shell
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol, final

from orvane.common.log import get_logger
from orvane.glassbox.approvals import ApprovalCard

_log = get_logger(__name__)

POLICY_ACTION: Final = "org.orvane.approve"
"""The polkit action id the shipped policy declares."""
PKACTION_TIMEOUT_S: Final = 5.0
_AUTHORIZED: Final = 0
_MEANINGS: Final = {
    1: "not_authorized",
    2: "no_authentication_agent",
    3: "dismissed",
    126: "malformed",
    127: "error",
}
_START_TIME_FIELD: Final = 22
"""`starttime` in proc(5) `stat`, counting from 1."""


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    """A process as polkit names it without races: pid, start time (clock ticks) and uid."""

    pid: int
    start_time: int
    uid: int


class _Process(Protocol):
    async def wait(self) -> int: ...

    def kill(self) -> None: ...


Spawn = Callable[..., Awaitable[_Process]]
Run = Callable[..., "subprocess.CompletedProcess[bytes]"]


def own_identity(*, proc: Path = Path("/proc"), uid: int | None = None) -> ProcessIdentity:
    """Identify this process for `pkcheck --process pid,start-time,uid`.

    Raises:
        OSError: `/proc/self/stat` cannot be read.
        ValueError: It is not in the proc(5) format.
    """
    stat = (proc / "self" / "stat").read_text(encoding="ascii")
    pid, _, rest = stat.partition(" (")
    # The command name may hold spaces and parentheses; the fields after its last ')' do not.
    fields = rest.rpartition(")")[2].split()
    return ProcessIdentity(
        pid=int(pid),
        start_time=int(fields[_START_TIME_FIELD - 3]),
        uid=os.getuid() if uid is None else uid,
    )


def polkit_installed(
    *,
    which: Callable[[str], str | None] = shutil.which,
    run: Run = subprocess.run,
) -> str | None:
    """Return `pkcheck`'s path if polkit and the Orvane policy are installed, else None."""
    pkaction, pkcheck = which("pkaction"), which("pkcheck")
    if pkaction is None or pkcheck is None:
        return None
    try:
        found = run(  # nosec B603 - fixed argv, absolute tool path, no shell
            [pkaction, "--action-id", POLICY_ACTION],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=PKACTION_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return pkcheck if found.returncode == 0 else None


@final
class PolkitAuthenticator:
    """A `SystemAuthenticator` that asks polkit about this daemon process."""

    def __init__(
        self,
        pkcheck: str,
        subject: ProcessIdentity,
        *,
        spawn: Spawn = asyncio.create_subprocess_exec,
    ) -> None:
        """Ask through `pkcheck` about `subject`; `spawn` starts it (replaced in tests)."""
        self._pkcheck = pkcheck
        self._subject = subject
        self._spawn = spawn

    async def authenticate(self, card: ApprovalCard, *, timeout_s: float) -> bool:
        """Show the polkit dialog; True only if polkit says this process is authorized."""
        subject = self._subject
        argv: Sequence[str] = (
            self._pkcheck,
            "--action-id",
            POLICY_ACTION,
            "--process",
            f"{subject.pid},{subject.start_time},{subject.uid}",
            "--allow-user-interaction",
        )
        try:
            process = await self._spawn(
                *argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            _log.warning("approval.system_auth_unavailable", approval=card.approval)
            return False
        try:
            code = await asyncio.wait_for(process.wait(), timeout_s)
        except TimeoutError:
            process.kill()
            await process.wait()
            _log.info("approval.system_auth_timed_out", approval=card.approval)
            return False
        if code != _AUTHORIZED:
            _log.info(
                "approval.system_auth_refused",
                approval=card.approval,
                reason=_MEANINGS.get(code, "unknown"),
            )
        return code == _AUTHORIZED
