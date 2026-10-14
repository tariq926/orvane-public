"""Talk to the model runtime only if a trusted user owns its port (ADR 0006).

Prompts carry Personal and Sensitive data. If the runtime is not running, any local user can bind
its loopback port and receive them. Before every call, the guard reads who owns every socket that
could accept the connection and refuses unless each is the user running Orvane or a configured
system account such as `ollama`.

A process that binds the port between the check and the connection is not detected; the window is
one call setup long, and while the runtime runs no other user can bind its port at all.
"""

from __future__ import annotations

import asyncio
import os
import pwd
from collections.abc import Callable
from contextlib import suppress
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from typing import Final, Protocol

from orvane.cognition.errors import (
    ModelConfigError,
    ModelRuntimeUntrustedError,
    ModelUnavailableError,
)
from orvane.cognition.tiers import OllamaSettings
from orvane.common.listeners import PROC_NET, ListenerLookupError, listening_uids


class RuntimeGuard(Protocol):
    """Decides, before each call, whether the runtime may receive a prompt."""

    async def verify(self) -> None:
        """Return if the runtime may receive a prompt; raise a `ModelError` otherwise."""
        ...


def system_uid(name: str) -> int:
    """Return the user id of the system account `name`.

    Raises:
        KeyError: If there is no such account.
    """
    return pwd.getpwnam(name).pw_uid


class RuntimeOwnerGuard:
    """Accepts the runtime only if trusted users own every socket that could accept the call."""

    def __init__(
        self,
        *,
        address: IPv4Address | IPv6Address,
        port: int,
        trusted_uids: frozenset[int],
        proc_net: Path = PROC_NET,
    ) -> None:
        """Guard connections to `address:port`.

        Args:
            address: The runtime's loopback address.
            port: The runtime's port.
            trusted_uids: Users allowed to own the runtime's listening socket.
            proc_net: Directory of the kernel's socket tables; replaced in tests.
        """
        self._address: Final = address
        self._port: Final = port
        self._trusted: Final = trusted_uids
        self._proc_net: Final = proc_net

    async def verify(self) -> None:
        """Check the owners of the runtime's port.

        Raises:
            ModelUnavailableError: If nothing listens on the port, so nothing is sent.
            ModelRuntimeUntrustedError: If an untrusted user owns a listening socket that could
                accept the call, or the owners cannot be determined on this system.
        """
        try:
            owners = await asyncio.to_thread(
                listening_uids, self._address, self._port, proc_net=self._proc_net
            )
        except ListenerLookupError as err:
            raise ModelRuntimeUntrustedError(
                "the model runtime's owner cannot be verified on this system"
            ) from err
        if not owners:
            raise ModelUnavailableError("nothing is listening on the model runtime's port")
        untrusted = sorted(owners - self._trusted)
        if untrusted:
            raise ModelRuntimeUntrustedError(
                f"the model runtime's port is held by an untrusted user (uid {untrusted[0]})"
            )


def runtime_owner_guard(
    settings: OllamaSettings,
    *,
    uid_of: Callable[[str], int] = system_uid,
    proc_net: Path = PROC_NET,
) -> RuntimeOwnerGuard:
    """Build the guard for `settings`, trusting the user running Orvane and `trusted_users`.

    Account names are resolved once, here, so a typo fails at startup rather than at every call.

    Args:
        settings: The runtime's address and trusted accounts.
        uid_of: Resolves an account name to its user id; replaced in tests.
        proc_net: Directory of the kernel's socket tables; replaced in tests.

    Raises:
        ModelConfigError: If a trusted account does not exist.
    """
    trusted = {os.geteuid()}
    for name in settings.trusted_users:
        uid: int | None = None
        with suppress(KeyError):
            uid = uid_of(name)
        if uid is None:
            raise ModelConfigError(f"the trusted user {name} does not exist")
        trusted.add(uid)
    return RuntimeOwnerGuard(
        address=settings.address,
        port=settings.port,
        trusted_uids=frozenset(trusted),
        proc_net=proc_net,
    )
