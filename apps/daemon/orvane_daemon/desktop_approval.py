"""Open Orvane's approval window for each approval that waits, and act on the answer (ADR 0034).

When an action waits for a yes or the system password, `ApprovalWindows.offer` starts the
window program (`orvane_daemon.approval_window`) with the card on its stdin and watches it:

- **Approve** grants the approval through the gateway as `Approver.DESKTOP`. For a tier 3
  action the gateway then shows the system password dialog, as for a typed approval;
- **Decline**, closing the window or letting it run out declines it;
- if the approval closes some other way (typed in the terminal, expired, stopped), the window
  is closed, so it can never grant something already decided.

Each outcome ends in a desktop notification, its text escaped, since notification servers render
markup. A card needing the code shown in the terminal gets no window: the code is typed there.
"""

from __future__ import annotations

import asyncio
import html
import json
import sys
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Final, Protocol, final

from orvane.common.errors import OrvaneError
from orvane.common.log import get_logger
from orvane.glassbox.approvals import ApprovalCard, Approver, Factor
from orvane.glassbox.errors import NoSuchApprovalError
from orvane_daemon.approval_window import EXIT_APPROVED, EXIT_DECLINED

WINDOW_MODULE: Final = "orvane_daemon.approval_window"
POLL_S: Final = 0.5
"""How often an open window checks that its approval is still waiting."""
NOTIFY_TIMEOUT_S: Final = 5.0

_log = get_logger(__name__)


class _Stdin(Protocol):
    def write(self, data: bytes) -> object: ...
    async def drain(self) -> None: ...
    def close(self) -> object: ...


class WindowProcess(Protocol):
    """The part of `asyncio.subprocess.Process` the windows use."""

    @property
    def stdin(self) -> _Stdin | None:
        """The window's input, where the card is written."""
        ...

    @property
    def returncode(self) -> int | None:
        """The exit status, once it has ended."""
        ...

    async def wait(self) -> int:
        """Wait for the window to end."""
        ...

    def kill(self) -> None:
        """End the window now."""
        ...


Spawn = Callable[..., Awaitable[WindowProcess]]


class _Approvals(Protocol):
    def peek(self, approval: str) -> object | None: ...


class Gateway(Protocol):
    """The part of `ActionGateway` the windows use."""

    @property
    def approvals(self) -> _Approvals:
        """The approvals waiting."""
        ...

    async def approve(self, approval: str, *, approver: Approver, principal: str) -> object:
        """Grant `approval` and run its action."""
        ...

    async def decline(self, approval: str) -> ApprovalCard:
        """Close `approval` without running it."""
        ...


class Notifier(Protocol):
    """Shows a desktop notification."""

    async def notify(self, title: str, body: str) -> None:
        """Show `title` and `body`; a notification that cannot be shown is not an error."""
        ...


class ApprovalOffers(Protocol):
    """Opens an approval window for a waiting approval (`ApprovalWindows`, or a test's fake)."""

    def offer(self, card: ApprovalCard, *, principal: str) -> bool:
        """Open a window for `card`; return whether one opens."""
        ...


def plain(text: str) -> str:
    """`text` escaped for a notification body, which notification servers read as markup."""
    return html.escape(text, quote=True)


@final
class NotifySend:
    """`Notifier` through `notify-send`, with a fixed argument vector and a timeout."""

    async def notify(self, title: str, body: str) -> None:
        """See `Notifier.notify`."""
        failure: str | None = None
        try:
            process = await asyncio.create_subprocess_exec(
                "notify-send",
                "--app-name=Orvane",
                "--",
                title,
                plain(body),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(process.wait(), timeout=NOTIFY_TIMEOUT_S)
        except (OSError, TimeoutError) as err:
            failure = type(err).__name__
        if failure is not None:
            _log.info("approval.notification_unavailable", reason=failure)


@final
class ApprovalWindows:
    """One approval window per waiting approval; see the module docstring."""

    def __init__(  # noqa: PLR0913 - the gateway, the notifier, and seams for tests
        self,
        gateway: Gateway,
        *,
        notifier: Notifier,
        describe: Callable[[OrvaneError], str],
        spawn: Spawn = asyncio.create_subprocess_exec,
        python: str = sys.executable,
        poll_s: float = POLL_S,
    ) -> None:
        """Bind the gateway; no window opens until `offer`.

        Args:
            gateway: Grants and declines approvals.
            notifier: Tells the user how each approval ended.
            describe: The sentence for a refusal, as it is spoken.
            spawn: Starts the window program (`asyncio.create_subprocess_exec`).
            python: The interpreter that runs it.
            poll_s: How often an open window checks its approval is still waiting.
        """
        self._gateway = gateway
        self._notifier = notifier
        self._describe = describe
        self._spawn = spawn
        self._python = python
        self._poll_s = poll_s
        self._tasks: set[asyncio.Task[None]] = set()

    def offer(self, card: ApprovalCard, *, principal: str) -> bool:
        """Open a window for `card`, asked for by `principal`; return whether one opens."""
        if card.factor is Factor.CODE:
            return False
        task = asyncio.get_running_loop().create_task(self._serve(card, principal))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def settle(self) -> None:
        """Wait until every open window has been answered or closed."""
        while self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

    async def aclose(self) -> None:
        """Close every open window, leaving its approval waiting."""
        for task in tuple(self._tasks):
            task.cancel()
        await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

    async def _serve(self, card: ApprovalCard, principal: str) -> None:
        failure: str | None = None
        try:
            window = await self._spawn(
                self._python,
                "-m",
                WINDOW_MODULE,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as err:
            failure = type(err).__name__
        if failure is not None:
            _log.warning("approval.window_unavailable", reason=failure)
            return
        try:
            await _send(window, card)
            code = await self._answer(window, card)
        finally:
            if window.returncode is None:
                window.kill()
                with suppress(ProcessLookupError):
                    await window.wait()
        if code == EXIT_APPROVED:
            await self._approve(card, principal)
        elif code == EXIT_DECLINED:
            await self._decline(card)
        elif code is not None:
            _log.info("approval.window_unavailable", reason="window")

    async def _answer(self, window: WindowProcess, card: ApprovalCard) -> int | None:
        """The window's exit status, or None once its approval closed some other way."""
        while True:
            try:
                return await asyncio.wait_for(asyncio.shield(window.wait()), timeout=self._poll_s)
            except TimeoutError:
                if self._gateway.approvals.peek(card.approval) is None:
                    return None

    async def _approve(self, card: ApprovalCard, principal: str) -> None:
        refused: str | None = None
        try:
            await self._gateway.approve(
                card.approval, approver=Approver.DESKTOP, principal=principal
            )
        except OrvaneError as err:
            refused = self._describe(err)
        if refused is not None:
            await self._notifier.notify("Not done", refused)
            return
        await self._notifier.notify("Done", card.summary)

    async def _decline(self, card: ApprovalCard) -> None:
        try:
            await self._gateway.decline(card.approval)
        except NoSuchApprovalError:
            return
        await self._notifier.notify("Declined", card.summary)


async def _send(window: WindowProcess, card: ApprovalCard) -> None:
    """Write the card's displayable parts to the window, then close its input."""
    stdin = window.stdin
    if stdin is None:
        return
    document = {
        "summary": card.summary,
        "consequence": card.consequence,
        "risk": int(card.risk),
        "reversibility": card.reversibility.value,
        "factor": card.factor.value,
        "expires_in_s": card.expires_in_s,
    }
    stdin.write(json.dumps(document).encode())
    await stdin.drain()
    stdin.close()
