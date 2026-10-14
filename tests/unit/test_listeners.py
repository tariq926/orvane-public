"""Who owns a listening socket is read from the kernel's own socket tables."""

import os
import socket
import sys
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path

import pytest
from assertions import assert_unchained

from orvane.common import listeners
from orvane.common.listeners import ListenerLookupError, listening_uids

HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid\n"
LISTEN, ESTABLISHED = "0A", "01"
LOOPBACK = IPv4Address("127.0.0.1")
ANY_IPV4 = str(IPv4Address(0))
ANY_IPV6 = str(IPv6Address(0))
PORT = 11434


def kernel_hex(address: IPv4Address | IPv6Address) -> str:
    """Encode an address as the kernel prints it: each 32-bit word in host (little-endian) order."""
    packed = address.packed
    words = (packed[i : i + 4][::-1] for i in range(0, len(packed), 4))
    return b"".join(words).hex().upper()


def row(address: str, port: int, uid: int, state: str = LISTEN) -> str:
    local = f"{kernel_hex(ip_address(address))}:{port:04X}"
    remote = f"{kernel_hex(ip_address(ANY_IPV6 if ':' in address else ANY_IPV4))}:0000"
    return (
        f"   0: {local} {remote} {state} 00000000:00000000 00:00000000 00000000 {uid:>5}"
        "        0 12081 1 0000000000000000 100 0 0 10 0\n"
    )


@pytest.fixture
def proc_net(tmp_path: Path):
    """Write fake `tcp` and `tcp6` tables and return their directory."""

    def write(tcp: list[str] | None = None, tcp6: list[str] | None = None) -> Path:
        for name, rows in (("tcp", tcp), ("tcp6", tcp6)):
            if rows is not None:
                (tmp_path / name).write_text(HEADER + "".join(rows), encoding="ascii")
        return tmp_path

    return write


def test_kernel_hex_matches_the_kernel_encoding_of_loopback():
    assert kernel_hex(LOOPBACK) == "0100007F"
    assert kernel_hex(IPv6Address("::1")) == "00000000000000000000000001000000"


def test_an_exact_listener_is_found(proc_net):
    path = proc_net(tcp=[row("127.0.0.1", PORT, 997)], tcp6=[])
    assert listening_uids(LOOPBACK, PORT, proc_net=path) == frozenset({997})


@pytest.mark.parametrize(
    ("tcp", "tcp6"),
    [
        ([row(ANY_IPV4, PORT, 997)], []),
        ([], [row(ANY_IPV6, PORT, 997)]),
        ([], [row("::ffff:127.0.0.1", PORT, 997)]),
        ([], [row("::ffff:0.0.0.0", PORT, 997)]),
    ],
    ids=["ipv4-wildcard", "dual-stack-wildcard", "ipv4-mapped", "ipv4-mapped-wildcard"],
)
def test_listeners_that_accept_ipv4_loopback_connections_are_found(proc_net, tcp, tcp6):
    assert listening_uids(LOOPBACK, PORT, proc_net=proc_net(tcp=tcp, tcp6=tcp6)) == {997}


@pytest.mark.parametrize(
    ("tcp", "tcp6"),
    [
        ([row("127.0.0.1", PORT + 1, 1001)], []),
        ([row("127.0.0.2", PORT, 1001)], []),
        ([row("127.0.0.1", PORT, 1001, state=ESTABLISHED)], []),
        ([], [row("::1", PORT, 1001)]),
        ([], [row("::ffff:127.0.0.2", PORT, 1001)]),
    ],
    ids=["other-port", "other-address", "not-listening", "ipv6-loopback", "other-mapped"],
)
def test_sockets_that_would_not_accept_the_connection_are_ignored(proc_net, tcp, tcp6):
    assert listening_uids(LOOPBACK, PORT, proc_net=proc_net(tcp=tcp, tcp6=tcp6)) == frozenset()


def test_ipv6_loopback_is_accepted_only_by_ipv6_listeners(proc_net):
    path = proc_net(
        tcp=[row(ANY_IPV4, PORT, 1001), row("127.0.0.1", PORT, 1002)],
        tcp6=[
            row("::1", PORT, 997),
            row(ANY_IPV6, PORT, 998),
            row("::2", PORT, 1003),
            row("::ffff:0.0.0.0", PORT, 1004),
        ],
    )
    assert listening_uids(IPv6Address("::1"), PORT, proc_net=path) == {997, 998}


@pytest.mark.parametrize(
    "ipv4",
    [row("127.0.0.1", PORT, 997), row(ANY_IPV4, PORT, 997)],
    ids=["exact", "wildcard"],
)
def test_an_ipv6_only_wildcard_beside_an_ipv4_listener_cannot_take_the_connection(proc_net, ipv4):
    """Linux refuses a dual-stack `[::]` bind while an IPv4 socket holds the port, so a `[::]`
    listener beside one is IPv6-only: counting it would let any user block every call."""
    path = proc_net(tcp=[ipv4], tcp6=[row(ANY_IPV6, PORT, 1001)])
    assert listening_uids(LOOPBACK, PORT, proc_net=path) == {997}


def test_an_ipv4_mapped_listener_also_rules_out_a_dual_stack_wildcard(proc_net):
    path = proc_net(tcp=[], tcp6=[row("::ffff:127.0.0.1", PORT, 997), row(ANY_IPV6, PORT, 1001)])
    assert listening_uids(LOOPBACK, PORT, proc_net=path) == {997}


def test_every_ipv4_listener_that_could_accept_the_connection_is_reported(proc_net):
    path = proc_net(tcp=[row("127.0.0.1", PORT, 997), row(ANY_IPV4, PORT, 1001)], tcp6=[])
    assert listening_uids(LOOPBACK, PORT, proc_net=path) == {997, 1001}


def test_an_ipv4_mapped_target_is_looked_up_as_ipv4(proc_net):
    path = proc_net(tcp=[row("127.0.0.1", PORT, 997)], tcp6=[])
    assert listening_uids(IPv6Address("::ffff:127.0.0.1"), PORT, proc_net=path) == {997}


def test_a_kernel_without_ipv6_has_no_ipv6_table(proc_net):
    path = proc_net(tcp=[row("127.0.0.1", PORT, 997)])
    assert listening_uids(LOOPBACK, PORT, proc_net=path) == {997}


def test_without_the_ipv4_table_ownership_cannot_be_determined(proc_net):
    with pytest.raises(ListenerLookupError, match="cannot be read") as caught:
        listening_uids(LOOPBACK, PORT, proc_net=proc_net(tcp6=[]))
    assert_unchained(caught.value)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads files whatever their mode")
def test_an_unreadable_ipv6_table_is_refused_rather_than_skipped(proc_net):
    path = proc_net(tcp=[row("127.0.0.1", PORT, 997)], tcp6=[])
    (path / "tcp6").chmod(0)
    with pytest.raises(ListenerLookupError, match="tcp6 cannot be read") as caught:
        listening_uids(LOOPBACK, PORT, proc_net=path)
    assert_unchained(caught.value)


def test_big_endian_hosts_print_addresses_in_network_order(proc_net, monkeypatch):
    monkeypatch.setattr(listeners, "_HOST_BYTE_ORDER", "big")
    big_endian = [
        f"   0: 7F000001:{PORT:04X} 00000000:0000 0A 0:0 0:0 0 997\n",
        f"   1: {'0' * 31}1:{PORT:04X} {'0' * 32}:0000 0A 0:0 0:0 0 998\n",
    ]
    path = proc_net(tcp=big_endian[:1], tcp6=big_endian[1:])
    assert listening_uids(LOOPBACK, PORT, proc_net=path) == {997}
    assert listening_uids(IPv6Address("::1"), PORT, proc_net=path) == {998}


@pytest.mark.parametrize(
    "line",
    [
        "   0: 0100007F:2CAA\n",
        "   0: 0100007F 00000000:0000 0A 0:0 0:0 0 997\n",
        "   0: 0100007F:ZZZZ 00000000:0000 0A 0:0 0:0 0 997\n",
        "   0: 0100007:2CAA 00000000:0000 0A 0:0 0:0 0 997\n",
        "   0: 0100007F:2CAA 00000000:0000 0A 0:0 0:0 0 root\n",
    ],
    ids=["short", "no-port", "bad-port", "bad-address", "bad-uid"],
)
def test_malformed_tables_are_refused(proc_net, line):
    with pytest.raises(ListenerLookupError, match="malformed") as caught:
        listening_uids(LOOPBACK, PORT, proc_net=proc_net(tcp=[line], tcp6=[]))
    assert_unchained(caught.value)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads the Linux kernel tables")
def test_a_real_listening_socket_is_attributed_to_this_user():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        assert listening_uids(LOOPBACK, port) == {os.geteuid()}
