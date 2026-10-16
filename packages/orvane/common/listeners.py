"""Who owns a listening TCP socket, read from the Linux kernel's socket tables.

Loopback keeps other machines out, not other local users: a process of any user can bind a free
loopback port and receive whatever Orvane sends to it. Before Orvane talks to a local service, it
checks which user owns every socket that could accept the connection. Another user cannot take a
port that is already bound (Linux allows `SO_REUSEPORT` sharing only within one user), so a
trusted owner means a trusted peer.

The tables are `/proc/net/tcp` and `/proc/net/tcp6`, which describe the reading process's own
network namespace, the one its connections use. Elsewhere the tables do not exist and ownership
cannot be determined, which callers must treat as untrusted.
"""

from __future__ import annotations

import re
import sys
from contextlib import suppress
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from typing import Final

from orvane.common.errors import OrvaneError

PROC_NET: Final = Path("/proc/net")

_LISTEN: Final = 0x0A
"""`TCP_LISTEN` in the kernel's state numbering."""

_IPV4_BYTES: Final = 4

_HOST_BYTE_ORDER: Final = sys.byteorder
"""The kernel prints each 32-bit word of an address in host byte order."""

_ROW: Final = re.compile(
    r"\s*\d+:\s+(?P<address>[0-9A-F]{8}|[0-9A-F]{32}):(?P<port>[0-9A-F]{4})"
    r"\s+\S+\s+(?P<state>[0-9A-F]{2})\s+\S+\s+\S+\s+\S+\s+(?P<uid>\d+)"
    r"(?:\s+\d+\s+(?P<inode>\d+))?(?:\s.*)?"
)


class ListenerLookupError(OrvaneError):
    """The owners of listening sockets cannot be determined."""


@dataclass(frozen=True, slots=True)
class ListeningSocket:
    """One listening TCP socket: where, whose, and its inode (to match a process's sockets)."""

    address: IPv4Address | IPv6Address
    port: int
    uid: int
    inode: int | None


def listening_sockets(*, proc_net: Path = PROC_NET) -> list[ListeningSocket]:
    """Return every listening TCP socket in this network namespace, mapped addresses unmapped.

    Blocking file I/O, like `listening_uids`.

    Raises:
        ListenerLookupError: If a table cannot be read or is malformed.
    """
    return [
        socket
        for name in ("tcp", "tcp6")
        for socket in _all_listeners(proc_net / name, required=name == "tcp")
    ]


def listening_uids(
    address: IPv4Address | IPv6Address, port: int, *, proc_net: Path = PROC_NET
) -> frozenset[int]:
    """Return the users owning every TCP socket that could accept a connection to `address:port`.

    IPv4-mapped addresses, on either side, are treated as the IPv4 addresses they map. For an
    IPv6 `address`, sockets bound to it or to the IPv6 wildcard qualify. For an IPv4 `address`,
    sockets bound to it or to the IPv4 wildcard qualify; an IPv6 wildcard qualifies only if no
    such socket exists. Linux refuses a dual-stack IPv6 wildcard while an IPv4 socket holds the
    port, so beside one it is IPv6-only and cannot take the connection; counting it would let any
    user block every connection by binding one.

    Blocking file I/O: async callers should run it in a worker thread. The kernel prints the
    tables while sockets come and go, so the result is a best-effort snapshot.

    Args:
        address: The address Orvane connects to.
        port: The port Orvane connects to.
        proc_net: Directory of the kernel's socket tables; replaced in tests.

    Returns:
        The owners' user ids; empty if nothing is listening.

    Raises:
        ListenerLookupError: If a table cannot be read or is malformed. A missing IPv6 table
            means the kernel has no IPv6; a missing IPv4 table means this is not Linux, or
            `/proc` is not mounted.
    """
    target = _unmapped(address)
    listeners = [
        socket
        for name in ("tcp", "tcp6")
        for socket in _listeners(proc_net / name, port, required=name == "tcp")
    ]
    if isinstance(target, IPv6Address):
        return _owners(listeners, IPv6Address, target)
    return _owners(listeners, IPv4Address, target) or _owners(listeners, IPv6Address, None)


def _owners(
    listeners: list[ListeningSocket],
    family: type[IPv4Address] | type[IPv6Address],
    target: IPv4Address | IPv6Address | None,
) -> frozenset[int]:
    """Owners of the `family` listeners bound to `target` or to the family's wildcard."""
    return frozenset(
        socket.uid
        for socket in listeners
        if isinstance(socket.address, family)
        and (socket.address.is_unspecified or socket.address == target)
    )


def _unmapped(address: IPv4Address | IPv6Address) -> IPv4Address | IPv6Address:
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _listeners(table: Path, port: int, *, required: bool) -> list[ListeningSocket]:
    """Return the sockets in `table` listening on `port`, with mapped addresses unmapped."""
    return [socket for socket in _all_listeners(table, required=required) if socket.port == port]


def _all_listeners(table: Path, *, required: bool) -> list[ListeningSocket]:
    """Return every socket in `table` that is listening, with mapped addresses unmapped."""
    text: str | None = None
    with suppress(OSError, UnicodeDecodeError):
        text = table.read_text(encoding="ascii")
    if text is None:
        if not required and not table.exists():
            return []
        raise ListenerLookupError(f"the kernel socket table {table.name} cannot be read")
    sockets = (_parse(line, table.name) for line in text.splitlines()[1:] if line.strip())
    return [socket for socket in sockets if socket is not None]


def _parse(line: str, table: str) -> ListeningSocket | None:
    """Parse one row; `None` if the socket is not listening."""
    match = _ROW.fullmatch(line)
    if match is None:
        raise ListenerLookupError(f"the kernel socket table {table} is malformed")
    if int(match["state"], 16) != _LISTEN:
        return None
    return ListeningSocket(
        address=_unmapped(_decode_address(match["address"])),
        port=int(match["port"], 16),
        uid=int(match["uid"]),
        inode=int(match["inode"]) if match["inode"] else None,
    )


def _decode_address(text: str) -> IPv4Address | IPv6Address:
    """Decode an address the kernel prints as 32-bit words, each in host byte order."""
    raw = bytes.fromhex(text)
    if _HOST_BYTE_ORDER == "little":
        raw = b"".join(raw[i : i + 4][::-1] for i in range(0, len(raw), 4))
    return IPv4Address(raw) if len(raw) == _IPV4_BYTES else IPv6Address(raw)
