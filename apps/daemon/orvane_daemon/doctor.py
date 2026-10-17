"""Probes for the security self-audit: gather facts about this machine for `audit` (ADR 0024).

Each probe reads one thing (listening sockets from `/proc`, permissions, the keychain, models,
the Outbox) and returns plain facts; the judging is done by `orvane.glassbox.self_audit`, which
is pure. Probes never read file contents or key values.
"""

from __future__ import annotations

import asyncio
import grp
import ipaddress
import os
import pwd
import re
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path
from typing import Final

import httpx

from orvane.cognition.errors import ModelConfigError
from orvane.cognition.tiers import load_models_config
from orvane.common.listeners import PROC_NET, ListenerLookupError, listening_sockets
from orvane.common.log import get_logger
from orvane.glassbox import egress_gate
from orvane.glassbox.egress_gate import Purpose
from orvane.glassbox.self_audit import (
    AuditFacts,
    AuditReport,
    Listener,
    ModelFact,
    PathFact,
    PathRole,
    RuntimeModelFact,
    audit,
)
from orvane.kernel.keychain import MASTER_KEY_ENTRY, SERVICE_NAME
from orvane.models.errors import ModelSupplyError
from orvane.models.manifest import MANIFEST_FILENAME, load_manifest
from orvane.models.runtime_pins import (
    RUNTIME_PINS_FILENAME,
    UNKNOWN_LICENCE,
    configured_models,
    load_runtime_pins,
    runtime_digests,
)
from orvane.models.store import MODELS_DIRNAME, ModelStore
from orvane.online.search import SEARCH_SETTINGS_FILENAME, load_search_settings
from orvane_daemon.auth import CLIENT_TOKEN_ENTRY, PasswordStore
from orvane_daemon.composition import DaemonServices

HOLDING_DIRNAME: Final = "outbox"
_log = get_logger(__name__)
_HTTP_PORT: Final = 80
RUNTIME_QUERY_TIMEOUT_S: Final = 3.0
_SOCKET: Final = re.compile(r"^socket:\[(\d+)\]$")
_LEDGER_FILES: Final = ("ledger.db", "ledger.db-wal", "ledger.db-shm")
_KEYS: Final = {MASTER_KEY_ENTRY: "ledger master key", CLIENT_TOKEN_ENTRY: "daemon client token"}


def daemon_listeners(proc: Path = Path("/proc")) -> tuple[Listener, ...] | None:
    """Return the addresses this process listens on, or None if the kernel tables cannot be read."""
    try:
        sockets = listening_sockets(proc_net=proc / "net")
    except ListenerLookupError:
        return None
    own = _own_socket_inodes(proc / "self" / "fd")
    return tuple(Listener(str(s.address), s.port) for s in sockets if s.inode in own)


def _own_socket_inodes(fds: Path) -> set[int]:
    inodes: set[int] = set()
    for fd in fds.iterdir():
        try:
            match = _SOCKET.match(str(fd.readlink()))
        except OSError:
            continue
        if match:
            inodes.add(int(match.group(1)))
    return inodes


def path_facts(data_dir: Path, config_dir: Path) -> tuple[PathFact, ...]:
    """Return the permissions of the data folder, Ledger and Outbox, and the config files."""
    private = [data_dir, *(data_dir / name for name in _LEDGER_FILES), data_dir / HOLDING_DIRNAME]
    config = [config_dir, *sorted(config_dir.glob("*.yaml"))]
    facts: list[PathFact] = []
    for role, paths in ((PathRole.PRIVATE, private), (PathRole.CONFIG, config)):
        for path in paths:
            try:
                status = path.stat()
            except FileNotFoundError:
                continue
            facts.append(
                PathFact(
                    role,
                    path,
                    status.st_mode & 0o777,
                    status.st_uid,
                    group_private=_group_is_private(status.st_gid, status.st_uid),
                )
            )
    return tuple(facts)


def _group_is_private(gid: int, uid: int) -> bool:
    """Whether `gid` is `uid`'s own group: named after the user, with no other members.

    Debian-style systems give each user such a group, so a group-writable file there is
    writable by its owner alone.
    """
    try:
        group = grp.getgrgid(gid)
        user = pwd.getpwuid(uid)
    except KeyError:
        return False
    return group.gr_name == user.pw_name and set(group.gr_mem) <= {user.pw_name}


def keychain_facts(store: PasswordStore) -> dict[str, bool]:
    """Return whether each Orvane keychain entry exists; never its value."""
    return {
        label: store.get_password(SERVICE_NAME, entry) is not None for entry, label in _KEYS.items()
    }


def model_facts(config_dir: Path, data_dir: Path) -> tuple[ModelFact, ...]:
    """Hash every installed model against its pin. Blocking, and slow for large models."""
    manifest = load_manifest(config_dir / MANIFEST_FILENAME)
    store = ModelStore(data_dir / MODELS_DIRNAME, manifest)
    facts: list[ModelFact] = []
    for entry in manifest.models:
        if not store.directory(entry.id).is_dir():
            continue
        intact = True
        try:
            store.verify(entry.id)
        except ModelSupplyError:
            intact = False
        facts.append(ModelFact(entry.id, entry.license, intact))
    return tuple(facts)


def outbox_orphans(root: Path, held: Iterable[str]) -> int:
    """Count holding-area slots whose file belongs to no waiting action."""
    if not root.is_dir():
        return 0
    owned = {Path(path).parent.name for path in held}
    return sum(1 for slot in root.iterdir() if slot.is_dir() and slot.name not in owned)


async def gather_facts(
    services: DaemonServices, *, config_dir: Path, keychain: PasswordStore, full: bool
) -> AuditFacts:
    """Gather everything the audit checks, from inside the running daemon.

    Args:
        services: The daemon's services, for policy, safe mode and the Outbox.
        config_dir: Where configuration and the model manifest live.
        keychain: Read for which entries exist.
        full: Also hash every installed model (slow; the start-up audit skips it).
    """
    stack = await services.gateway.history.current()
    held = [
        str(entry.undo.args.get("held"))
        for entry in stack.entries()
        if entry.held and entry.undo is not None
    ]
    return AuditFacts(
        uid=os.getuid(),
        listeners=await asyncio.to_thread(daemon_listeners),
        paths=await asyncio.to_thread(path_facts, services.data_dir, config_dir),
        keys=await asyncio.to_thread(keychain_facts, keychain),
        modes=services.modes.modes,
        safe_mode=await services.gateway.brake.safe_mode(),
        outbox_orphans=await asyncio.to_thread(
            outbox_orphans, services.data_dir / HOLDING_DIRNAME, held
        ),
        models=await asyncio.to_thread(model_facts, config_dir, services.data_dir)
        if full
        else None,
        exposed_services=await asyncio.to_thread(
            exposed_services, await asyncio.to_thread(service_ports, config_dir)
        ),
        runtime_models=await asyncio.to_thread(runtime_model_facts, config_dir),
    )


def runtime_model_facts(
    config_dir: Path, *, transport: httpx.BaseTransport | None = None
) -> tuple[RuntimeModelFact, ...] | None:
    """The configured runtime models against their pins; None if the runtime cannot be asked.

    Args:
        config_dir: Where `models.yaml` and `runtime-pins.yaml` are.
        transport: Replaces the runtime, in tests; it is gated all the same.
    """
    try:
        config = load_models_config(config_dir / "models.yaml")
        pins = load_runtime_pins(config_dir / RUNTIME_PINS_FILENAME)
        with egress_gate.client(
            Purpose.LOCAL_MODEL,
            base_url=config.backend.base_url,
            timeout=httpx.Timeout(RUNTIME_QUERY_TIMEOUT_S),
            transport=transport,
        ) as ollama:
            digests = runtime_digests(ollama)
    except (ModelConfigError, ValueError, OSError, httpx.HTTPError):
        return None
    facts = []
    for name in sorted(configured_models(config)):
        pin = pins.pin_of(name)
        digest = digests.get(name)
        facts.append(
            RuntimeModelFact(
                name,
                installed=digest is not None,
                pinned=pin is not None,
                intact=pin is None or digest is None or digest == pin.digest,
                licence=UNKNOWN_LICENCE if pin is None else pin.license,
            )
        )
    return tuple(facts)


def service_ports(config_dir: Path) -> dict[str, int]:
    """The ports of the local services Orvane talks to: the model runtime and, if set, search."""
    ports: dict[str, int] = {}
    with suppress(ModelConfigError, ValueError, OSError):
        ports["Ollama"] = load_models_config(config_dir / "models.yaml").backend.port
    with suppress(ValueError, OSError):
        search = load_search_settings(config_dir / SEARCH_SETTINGS_FILENAME)
        if search is not None:
            ports["SearXNG"] = httpx.URL(search.base_url).port or _HTTP_PORT
    return ports


def exposed_services(
    services: dict[str, int], *, proc_net: Path = PROC_NET
) -> tuple[str, ...] | None:
    """Name each of `services` that listens beyond loopback; None if the tables are unreadable."""
    try:
        sockets = listening_sockets(proc_net=proc_net)
    except ListenerLookupError:
        return None
    exposed_ports = {s.port for s in sockets if not ipaddress.ip_address(s.address).is_loopback}
    return tuple(
        f"{name} (port {port})" for name, port in sorted(services.items()) if port in exposed_ports
    )


async def run_audit(
    services: DaemonServices, *, config_dir: Path, keychain: PasswordStore, full: bool
) -> AuditReport:
    """Gather the facts and audit them."""
    facts = await gather_facts(services, config_dir=config_dir, keychain=keychain, full=full)
    return audit(facts)
