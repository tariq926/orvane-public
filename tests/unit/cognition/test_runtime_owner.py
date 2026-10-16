"""Orvane talks to the model runtime only if a trusted user owns its port."""

import os
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path

import pytest
from assertions import assert_unchained

from orvane.cognition.errors import (
    ModelConfigError,
    ModelRuntimeUntrustedError,
    ModelUnavailableError,
)
from orvane.cognition.runtime_owner import (
    DEFAULT_OVERFLOW_UID,
    RuntimeOwnerGuard,
    runtime_owner_guard,
    system_uid,
)
from orvane.cognition.tiers import OllamaSettings

HEADER = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid\n"
# The guard always trusts whoever runs Orvane, so both must differ from the test runner's uid
# (GitHub's runner user is 1001, a natural pick for an intruder).
OLLAMA_UID, INTRUDER_UID = os.geteuid() + 500, os.geteuid() + 1000
ACCOUNTS = {"ollama": OLLAMA_UID}
LOOPBACK = IPv4Address("127.0.0.1")
PORT = 11434
SETTINGS = OllamaSettings(
    kind="ollama", base_url="http://127.0.0.1:11434", keep_alive="30m", trusted_users=("ollama",)
)


def listener(uid: int, port: int = PORT, address: str = "0100007F") -> str:
    return (
        f"   0: {address}:{port:04X} 00000000:0000 0A 00000000:00000000 00:00000000 00000000"
        f" {uid:>5}        0 1 1 0000000000000000 100 0 0 10 0\n"
    )


def tables(tmp_path: Path, *rows: str) -> Path:
    (tmp_path / "tcp").write_text(HEADER + "".join(rows), encoding="ascii")
    (tmp_path / "tcp6").write_text(HEADER, encoding="ascii")
    return tmp_path


def guard(proc_net: Path, trusted: frozenset[int] = frozenset({OLLAMA_UID})) -> RuntimeOwnerGuard:
    return RuntimeOwnerGuard(address=LOOPBACK, port=PORT, trusted_uids=trusted, proc_net=proc_net)


async def test_a_runtime_owned_by_a_trusted_user_is_accepted(tmp_path):
    await guard(tables(tmp_path, listener(OLLAMA_UID))).verify()


async def test_a_port_held_by_another_user_is_refused(tmp_path):
    with pytest.raises(ModelRuntimeUntrustedError, match=rf"untrusted user \(uid {INTRUDER_UID}\)"):
        await guard(tables(tmp_path, listener(INTRUDER_UID))).verify()


async def test_one_untrusted_listener_among_trusted_ones_is_refused(tmp_path):
    proc_net = tables(tmp_path, listener(OLLAMA_UID), listener(INTRUDER_UID, address="00000000"))
    with pytest.raises(ModelRuntimeUntrustedError):
        await guard(proc_net).verify()


async def test_an_ipv6_only_squatter_cannot_block_calls_to_an_ipv4_runtime(tmp_path):
    proc_net = tables(tmp_path, listener(OLLAMA_UID))
    (proc_net / "tcp6").write_text(HEADER + listener(INTRUDER_UID, address="0" * 32))
    await guard(proc_net).verify()


async def test_listeners_on_other_ports_do_not_matter(tmp_path):
    await guard(tables(tmp_path, listener(OLLAMA_UID), listener(INTRUDER_UID, PORT + 1))).verify()


async def test_nothing_listening_is_unavailable_without_connecting(tmp_path):
    with pytest.raises(ModelUnavailableError, match="nothing is listening"):
        await guard(tables(tmp_path)).verify()


async def test_a_system_without_socket_tables_cannot_verify_and_is_refused(tmp_path):
    with pytest.raises(ModelRuntimeUntrustedError, match="cannot be verified"):
        await guard(tmp_path).verify()


async def test_the_user_running_orvane_and_the_named_users_are_trusted(tmp_path):
    proc_net = tables(tmp_path, listener(os.geteuid()))
    built = runtime_owner_guard(SETTINGS, uid_of=ACCOUNTS.__getitem__, proc_net=proc_net)
    await built.verify()
    (proc_net / "tcp").write_text(HEADER + listener(OLLAMA_UID), encoding="ascii")
    await built.verify()
    (proc_net / "tcp").write_text(HEADER + listener(INTRUDER_UID), encoding="ascii")
    with pytest.raises(ModelRuntimeUntrustedError):
        await built.verify()


async def test_the_guard_checks_the_configured_address_and_port(tmp_path):
    settings = SETTINGS.model_copy(update={"base_url": "http://[::1]:8080"})
    row = listener(INTRUDER_UID, port=8080).replace("0100007F", "00000000000000000000000001000000")
    (tmp_path / "tcp").write_text(HEADER, encoding="ascii")
    (tmp_path / "tcp6").write_text(HEADER + row, encoding="ascii")
    built = runtime_owner_guard(settings, uid_of=ACCOUNTS.__getitem__, proc_net=tmp_path)
    with pytest.raises(ModelRuntimeUntrustedError):
        await built.verify()


def test_an_unknown_trusted_user_is_a_configuration_error():
    def no_such_user(name: str) -> int:
        raise KeyError(name)

    with pytest.raises(ModelConfigError, match="trusted user ollama does not exist") as caught:
        runtime_owner_guard(SETTINGS, uid_of=no_such_user)
    assert_unchained(caught.value)


@pytest.mark.parametrize(
    ("published", "overflow_uid"),
    [("70000\n", 70000), (None, DEFAULT_OVERFLOW_UID), ("garbage", DEFAULT_OVERFLOW_UID)],
    ids=["published", "missing", "malformed"],
)
def test_the_overflow_user_cannot_be_trusted(tmp_path, published, overflow_uid):
    path = tmp_path / "overflowuid"
    if published is not None:
        path.write_text(published, encoding="ascii")
    with pytest.raises(ModelConfigError, match="overflow user") as caught:
        runtime_owner_guard(SETTINGS, uid_of=lambda name: overflow_uid, overflow_uid_file=path)
    assert_unchained(caught.value)


async def test_root_is_not_trusted_unless_listed(tmp_path):
    proc_net = tables(tmp_path, listener(0))
    with pytest.raises(ModelRuntimeUntrustedError, match=r"uid 0\)"):
        await runtime_owner_guard(SETTINGS, uid_of=ACCOUNTS.__getitem__, proc_net=proc_net).verify()
    listed = SETTINGS.model_copy(update={"trusted_users": ("ollama", "root")})
    accounts = {**ACCOUNTS, "root": 0}.__getitem__
    await runtime_owner_guard(listed, uid_of=accounts, proc_net=proc_net).verify()


async def test_refusals_are_logged_without_content(tmp_path, caplog):
    with pytest.raises(ModelRuntimeUntrustedError):
        await guard(tables(tmp_path, listener(INTRUDER_UID))).verify()
    (record,) = [r for r in caplog.records if "model.runtime_refused" in r.getMessage()]
    assert "untrusted_owner" in record.getMessage()
    assert str(INTRUDER_UID) in record.getMessage()


def test_the_system_lookup_resolves_real_accounts():
    pwd = pytest.importorskip("pwd")
    try:
        current = pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        pytest.skip("this user has no account entry")
    assert system_uid(current) == os.geteuid()
    with pytest.raises(KeyError):
        system_uid("no-such-account-orvane")


def test_settings_expose_the_address_and_port_they_connect_to():
    assert (SETTINGS.address, SETTINGS.port) == (LOOPBACK, PORT)
    ipv6 = SETTINGS.model_copy(update={"base_url": "http://[::1]:8080"})
    assert (ipv6.address, ipv6.port) == (IPv6Address("::1"), 8080)
    assert ipv6.origin == ("http", "::1", 8080)
    assert SETTINGS.origin == ("http", "127.0.0.1", PORT)
    default_port = SETTINGS.model_copy(update={"base_url": "http://127.0.0.1"})
    assert default_port.port == 80
