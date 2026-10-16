"""The self-audit's probes: what the daemon listens on, who can read its files, what is orphaned."""

from __future__ import annotations

from pathlib import Path

import pytest

from orvane.glassbox.self_audit import Listener, PathRole
from orvane_daemon.doctor import (
    daemon_listeners,
    keychain_facts,
    outbox_orphans,
    parse_proc_net,
    path_facts,
)

_REST = "00000000:00000000 00:00000000 00000000"
TCP = (
    "  sl  local_address rem_address st tx_queue rx_queue tr tm->when retrnsmt uid timeout inode\n"
    f"   0: 0100007F:2231 00000000:0000 0A {_REST}  1000        0 111 1\n"
    f"   1: 00000000:0016 00000000:0000 0A {_REST}     0        0 222 1\n"
    f"   2: 0100007F:9C40 0100007F:2231 01 {_REST}  1000        0 333 1\n"
)
TCP6 = (
    "  sl  local_address                         remote_address                        st ...\n"
    "   0: 00000000000000000000000001000000:2231 00000000000000000000000000000000:0000 0A "
    "00000000:00000000 00:00000000 00000000  1000        0 444 1\n"
    "   1: 00000000000000000000000000000000:2231 00000000000000000000000000000000:0000 0A "
    "00000000:00000000 00:00000000 00000000  1000        0 555 1\n"
    "   2: 0000000000000000FFFF00000100007F:2232 00000000000000000000000000000000:0000 0A "
    "00000000:00000000 00:00000000 00000000  1000        0 666 1\n"
)


def test_listening_sockets_are_read_from_proc_net_tcp() -> None:
    assert parse_proc_net(TCP, ipv6=False) == [("127.0.0.1", 8753, 111), ("0.0.0.0", 22, 222)]  # noqa: S104 - a parsed address, not a bind


def test_ipv6_and_mapped_addresses_are_decoded() -> None:
    assert parse_proc_net(TCP6, ipv6=True) == [
        ("::1", 8753, 444),
        ("::", 8753, 555),
        ("::ffff:127.0.0.1", 8754, 666),
    ]


def test_only_this_processs_sockets_count(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    (proc / "net" / "tcp").write_text(TCP)
    (proc / "net" / "tcp6").write_text(TCP6)
    fds = proc / "self" / "fd"
    fds.mkdir(parents=True)
    (fds / "3").symlink_to("socket:[111]")
    (fds / "4").symlink_to("socket:[555]")
    (fds / "5").symlink_to("/dev/null")

    assert daemon_listeners(proc) == (Listener("127.0.0.1", 8753), Listener("::", 8753))


def test_path_facts_cover_the_data_folder_ledger_and_config(tmp_path: Path) -> None:
    data, config = tmp_path / "data", tmp_path / "config"
    (data / "outbox").mkdir(parents=True)
    config.mkdir()
    (data / "ledger.db").write_text("x")
    (data / "ledger.db-wal").write_text("x")
    (config / "modes.yaml").write_text("x")
    (data / "ledger.db").chmod(0o644)

    facts = {(f.role, f.path.name): f.mode for f in path_facts(data, config)}

    assert facts[(PathRole.PRIVATE, "ledger.db")] == 0o644
    assert (PathRole.PRIVATE, "ledger.db-wal") in facts
    assert (PathRole.PRIVATE, "outbox") in facts
    assert (PathRole.PRIVATE, "data") in facts
    assert (PathRole.CONFIG, "config") in facts
    assert (PathRole.CONFIG, "modes.yaml") in facts


class _Keychain:
    def __init__(self, present: set[str]) -> None:
        self.present = present

    def get_password(self, service_name: str, username: str, /) -> str | None:
        return "a value that must never be reported" if username in self.present else None


def test_keychain_facts_say_only_whether_each_key_exists() -> None:
    facts = keychain_facts(_Keychain({"ledger-master-key.v1"}))

    assert facts == {"ledger master key": True, "daemon client token": False}
    assert "must never" not in str(facts)


def test_orphans_are_holding_slots_no_waiting_action_owns(tmp_path: Path) -> None:
    root = tmp_path / "outbox"
    for slot in ("aaaa", "bbbb", "cccc"):
        (root / slot).mkdir(parents=True)
        (root / slot / "file.txt").write_text("x")

    held = [str(root / "aaaa" / "file.txt")]

    assert outbox_orphans(root, held) == 2
    assert outbox_orphans(tmp_path / "missing", held) == 0


@pytest.mark.parametrize("line", ["", "garbage", "   0: zz:yy 0:0 0A"])
def test_unreadable_lines_are_skipped(line: str) -> None:
    assert parse_proc_net("header\n" + line + "\n", ipv6=False) == []
