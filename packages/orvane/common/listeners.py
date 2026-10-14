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

_ROW: Final = re.compile(
    r"\s*\d+:\s+(?P<address>[0-9A-F]{8}|[0-9A-F]{32}):(?P<port>[0-9A-F]{4})"
    r"\s+\S+\s+(?P<state>[0-9A-F]{2})\s+\S+\s+\S+\s+\S+\s+(?P<uid>\d+)(?:\s.*)?"
)


class ListenerLookupError(OrvaneError):
    """The owners of listening sockets cannot be determined."""


@dataclass(frozen=True, slots=True)
class _Socket:
    address: IPv4Address | IPv6Address
    port: int
    listening: bool
    uid: int


def listening_uids(
    address: IPv4Address | IPv6Address, port: int, *, proc_net: Path = PROC_NET
) -> frozenset[int]:
    """Return the users owning every TCP socket that could accept a connection to `address:port`.

    A socket qualifies if it listens on `port` at `address` itself, at a wildcard of a family
    that accepts it, or at the IPv4-mapped form of an IPv4 `address`. An IPv6 wildcard is
    counted for IPv4 too, since it may be dual-stack; reporting a socket that would not accept
    the connection can only make a caller stricter.

    Blocking file I/O: async callers should run it in a worker thread.

    Args:
        address: The address Orvane connects to.
        port: The port Orvane connects to.
        proc_net: Directory of the kernel's socket tables; replaced in tests.

    Returns:
        The owners' user ids; empty if nothing is listening.

    Raises:
        ListenerLookupError: If the IPv4 table cannot be read (not Linux, or no `/proc`), or a
            table is malformed. A missing IPv6 table means the kernel has no IPv6.
    """
    uids = {
        socket.uid
        for name in ("tcp", "tcp6")
        for socket in _sockets(proc_net / name, required=name == "tcp")
        if socket.listening and socket.port == port and _accepts(socket.address, address)
    }
    return frozenset(uids)


def _accepts(bound: IPv4Address | IPv6Address, target: IPv4Address | IPv6Address) -> bool:
    if bound == target:
        return True
    if isinstance(bound, IPv6Address):
        return bound.is_unspecified or (
            bound.ipv4_mapped is not None and bound.ipv4_mapped == target
        )
    return bound.is_unspecified and isinstance(target, IPv4Address)


def _sockets(table: Path, *, required: bool) -> list[_Socket]:
    text: str | None = None
    with suppress(OSError, UnicodeDecodeError):
        text = table.read_text(encoding="ascii")
    if text is None:
        if not required and not table.exists():
            return []
        raise ListenerLookupError(f"the kernel socket table {table.name} cannot be read")
    return [_parse(line, table.name) for line in text.splitlines()[1:] if line.strip()]


def _parse(line: str, table: str) -> _Socket:
    match = _ROW.fullmatch(line)
    if match is None:
        raise ListenerLookupError(f"the kernel socket table {table} is malformed")
    return _Socket(
        address=_decode_address(match["address"]),
        port=int(match["port"], 16),
        listening=int(match["state"], 16) == _LISTEN,
        uid=int(match["uid"]),
    )


def _decode_address(text: str) -> IPv4Address | IPv6Address:
    """Decode an address printed as 32-bit words, each in host (little-endian) byte order."""
    raw = bytes.fromhex(text)
    packed = b"".join(raw[i : i + 4][::-1] for i in range(0, len(raw), 4))
    return IPv4Address(packed) if len(packed) == _IPV4_BYTES else IPv6Address(packed)
