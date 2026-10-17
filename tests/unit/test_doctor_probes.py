"""The self-audit's probes: what the daemon listens on, who can read its files, what is orphaned."""

from __future__ import annotations

import shutil
from pathlib import Path

import httpx

from orvane.glassbox.self_audit import Listener, PathRole, RuntimeModelFact
from orvane_daemon.doctor import (
    daemon_listeners,
    exposed_services,
    keychain_facts,
    outbox_orphans,
    path_facts,
    runtime_model_facts,
)

CONFIG = Path(__file__).resolve().parents[2] / "config"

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


def test_unreadable_kernel_tables_skip_the_check(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    (proc / "net" / "tcp").write_text("header\n   0: garbage\n")
    (proc / "self" / "fd").mkdir(parents=True)

    assert daemon_listeners(proc) is None
    assert daemon_listeners(tmp_path / "no-proc") is None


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


def test_services_listening_beyond_loopback_are_named(tmp_path: Path) -> None:
    proc_net = tmp_path / "net"
    proc_net.mkdir()
    (proc_net / "tcp").write_text(TCP)
    (proc_net / "tcp6").write_text(TCP6)

    exposed = exposed_services({"Ollama": 8753, "SearXNG": 8754, "SSH": 22}, proc_net=proc_net)

    # 8753 also listens on "::" and 22 on 0.0.0.0; 8754 only on IPv4-mapped loopback.
    assert exposed == ("Ollama (port 8753)", "SSH (port 22)")


def test_unreadable_tables_leave_service_exposure_unknown(tmp_path: Path) -> None:
    assert exposed_services({"Ollama": 11434}, proc_net=tmp_path / "missing") is None


def _fake_ollama(digests: dict[str, str]) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        tags = [{"name": name, "digest": digest} for name, digest in digests.items()]
        return httpx.Response(200, json={"models": tags})

    return httpx.MockTransport(answer)


def _config(tmp_path: Path, pins: str) -> Path:
    config = tmp_path / "config"
    shutil.copytree(CONFIG, config)
    (config / "runtime-pins.yaml").write_text(pins)
    return config


PLANNER = "huihui_ai/qwen3-abliterated:4b-instruct-2507-q4_K_M"


def test_runtime_models_are_compared_with_their_pins(tmp_path: Path) -> None:
    config = _config(
        tmp_path,
        "version: 1\nmodels:\n"
        f"  - name: {PLANNER}\n    digest: sha256:{'a' * 64}\n    license: Apache-2.0\n",
    )

    same = runtime_model_facts(config, transport=_fake_ollama({PLANNER: "a" * 64}))
    swapped = runtime_model_facts(config, transport=_fake_ollama({PLANNER: "b" * 64}))
    gone = runtime_model_facts(config, transport=_fake_ollama({}))

    assert same == (RuntimeModelFact(PLANNER, True, True, True, "Apache-2.0"),)
    assert swapped == (RuntimeModelFact(PLANNER, True, True, False, "Apache-2.0"),)
    assert gone == (RuntimeModelFact(PLANNER, False, True, True, "Apache-2.0"),)


def test_an_unreachable_runtime_leaves_its_models_unknown(tmp_path: Path) -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    config = _config(tmp_path, "version: 1\nmodels: []\n")

    assert runtime_model_facts(config, transport=httpx.MockTransport(refused)) is None
