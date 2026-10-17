"""The security self-audit: is this installation set up safely? (catalog 94, U21, ADR 0024).

`audit` is a pure function over `AuditFacts`, which probes gather from the machine (see
`orvane_daemon.doctor`). Each check yields one `Finding`: OK, WARN, FAIL, or SKIP when its facts
could not be gathered (a skipped check is never reported as passed). The daemon refuses to serve
when any check fails.

Findings name paths, model ids, ports and mode names, never file contents or keys.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

from orvane.glassbox.modes import ModeDefinition
from orvane.kernel.risk import RiskTier

OPEN_LICENCES: Final = frozenset(
    {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "MPL-2.0", "CC-BY-4.0", "CC0-1.0"}
)
"""Licences that put no restriction on how Orvane may be used; others are flagged for review."""
RUNTIME_LICENCES: Final = OPEN_LICENCES | {"Qwen"}
"""Open for runtime models too; the Qwen licence restricts only very large commercial use."""
_WORLD_ANY: Final = 0o007
_GROUP_ANY: Final = 0o070
_WORLD_WRITE: Final = 0o002
_GROUP_WRITE: Final = 0o020


class Status(StrEnum):
    """How a check came out, from best to worst."""

    SKIP = "skip"
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"


_RANK: Final = {Status.SKIP: 0, Status.OK: 1, Status.WARN: 2, Status.FAIL: 3}


class PathRole(StrEnum):
    """What a path holds, which decides what its permissions must be."""

    PRIVATE = "private"
    """The data folder, the Ledger and the Outbox: no one else may read them."""
    CONFIG = "config"
    """Policy and configuration: no one else may change them."""


@dataclass(frozen=True, slots=True)
class PathFact:
    """A path's permission bits and owner.

    Attributes:
        role: What it holds.
        path: Where it is.
        mode: Its permission bits.
        owner: Its owner's uid.
        group_private: Whether its group is the user's own private group (named after the user,
            with no other members), so group permissions give no one else access.
    """

    role: PathRole
    path: Path
    mode: int
    owner: int
    group_private: bool = False


@dataclass(frozen=True, slots=True)
class Listener:
    """An address and port this process listens on."""

    address: str
    port: int


@dataclass(frozen=True, slots=True)
class ModelFact:
    """An installed model: its licence, and whether its files match their pinned hashes."""

    model: str
    licence: str
    intact: bool


@dataclass(frozen=True, slots=True)
class RuntimeModelFact:
    """A model the runtime serves for Orvane, against its pin (U20, 4.6).

    Attributes:
        name: The model's name in the runtime.
        installed: Whether the runtime has it.
        pinned: Whether `config/runtime-pins.yaml` pins it.
        intact: Whether its digest matches the pin (True when there is nothing to compare).
        licence: Its recognised licence, or `unknown`.
    """

    name: str
    installed: bool
    pinned: bool
    intact: bool
    licence: str


@dataclass(frozen=True, slots=True)
class AuditFacts:
    """Everything the checks look at. None means it could not be gathered: the check is skipped.

    Attributes:
        uid: The user Orvane runs as.
        listeners: The daemon's listening sockets.
        paths: Private and config paths with their permissions.
        keys: Whether each keychain entry exists (never its value).
        modes: The policy modes, by name.
        safe_mode: Whether safe mode is on.
        outbox_orphans: Holding-area slots no waiting action owns.
        models: The installed models.
        exposed_services: Local services Orvane uses (the model runtime, search) that listen
            beyond this computer, by name and port.
        runtime_models: The runtime's models Orvane is configured to use, against their pins.
    """

    uid: int
    listeners: tuple[Listener, ...] | None
    paths: tuple[PathFact, ...]
    keys: Mapping[str, bool]
    modes: Mapping[str, ModeDefinition]
    safe_mode: bool | None
    outbox_orphans: int | None
    models: tuple[ModelFact, ...] | None
    exposed_services: tuple[str, ...] | None = None
    runtime_models: tuple[RuntimeModelFact, ...] | None = None


@dataclass(frozen=True, slots=True)
class Finding:
    """One check's result: what it found and how to fix it."""

    check: str
    status: Status
    detail: str
    fix: str | None = None


@dataclass(frozen=True, slots=True)
class AuditReport:
    """Every finding, and the worst status among them."""

    findings: tuple[Finding, ...]

    @property
    def status(self) -> Status:
        """The worst status of any finding; skipped checks count as passed for this purpose."""
        worst = max((f.status for f in self.findings), key=_RANK.__getitem__, default=Status.OK)
        return Status.OK if worst is Status.SKIP else worst

    @property
    def failures(self) -> tuple[Finding, ...]:
        """The findings that stop the daemon."""
        return tuple(f for f in self.findings if f.status is Status.FAIL)


def audit(facts: AuditFacts) -> AuditReport:
    """Run every check over `facts`."""
    return AuditReport(tuple(check(facts) for check in _CHECKS))


def _not_root(facts: AuditFacts) -> Finding:
    if facts.uid == 0:
        return Finding(
            "not_root",
            Status.FAIL,
            "Orvane is running as root.",
            "Run it as your own user; it never needs administrator rights.",
        )
    return Finding("not_root", Status.OK, "Orvane runs as an ordinary user.")


def _loopback_only(facts: AuditFacts) -> Finding:
    if facts.listeners is None:
        return Finding("loopback_only", Status.SKIP, "The daemon's sockets were not inspected.")
    exposed = sorted(
        {f"{s.address}:{s.port}" for s in facts.listeners if not _is_loopback(s.address)}
    )
    if exposed:
        return Finding(
            "loopback_only",
            Status.FAIL,
            f"The daemon listens beyond this machine on {', '.join(exposed)}.",
            "Unset ORVANE_DAEMON_HOST; Orvane is reachable only from this computer.",
        )
    return Finding("loopback_only", Status.OK, "The daemon listens on loopback only.")


def _is_loopback(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback
    return ip.is_loopback


def _private_data(facts: AuditFacts) -> Finding:
    bad = [
        p
        for p in facts.paths
        if p.role is PathRole.PRIVATE
        and (p.owner != facts.uid or _shared(p, world=_WORLD_ANY, group=_GROUP_ANY))
    ]
    if bad:
        names = ", ".join(str(p.path) for p in bad)
        return Finding(
            "private_data",
            Status.FAIL,
            f"Others can read, or another user owns: {names}.",
            f"chmod -R go-rwx {' '.join(str(p.path) for p in bad)}  (and chown them to yourself)",
        )
    return Finding("private_data", Status.OK, "The Ledger and data folder are private.")


def _shared(fact: PathFact, *, world: int, group: int) -> bool:
    """Whether `fact` grants others the bits in `world`, or a shared group the bits in `group`."""
    return bool(fact.mode & world) or (bool(fact.mode & group) and not fact.group_private)


def _config_protected(facts: AuditFacts) -> Finding:
    bad = [
        p
        for p in facts.paths
        if p.role is PathRole.CONFIG and _shared(p, world=_WORLD_WRITE, group=_GROUP_WRITE)
    ]
    if bad:
        names = " ".join(str(p.path) for p in bad)
        return Finding(
            "config_protected",
            Status.FAIL,
            f"Others can change Orvane's configuration: {names}.",
            f"chmod go-w {names}",
        )
    return Finding("config_protected", Status.OK, "Only you can change the configuration.")


def _keys(facts: AuditFacts) -> Finding:
    missing = sorted(name for name, present in facts.keys.items() if not present)
    if missing:
        return Finding(
            "keys",
            Status.WARN,
            f"Missing from the keychain: {', '.join(missing)}.",
            "Start orvane-daemon once; it creates them.",
        )
    return Finding("keys", Status.OK, "The Ledger key and client token are in the keychain.")


def _policy(facts: AuditFacts) -> Finding:
    unconfirmed = sorted(
        name
        for name, mode in facts.modes.items()
        if RiskTier.DESTRUCTIVE in mode.allow_tiers
        and RiskTier.DESTRUCTIVE not in mode.confirm_tiers
    )
    if unconfirmed:
        return Finding(
            "policy",
            Status.FAIL,
            f"These modes run tier 3 actions without confirmation: {', '.join(unconfirmed)}.",
            "Add 3 to confirm_tiers in config/modes.yaml.",
        )
    forbidden = sorted(n for n, m in facts.modes.items() if RiskTier.FORBIDDEN in m.allow_tiers)
    if forbidden:
        return Finding(
            "policy",
            Status.WARN,
            f"These modes list tier 4, which is always denied: {', '.join(forbidden)}.",
            "Remove 4 from allow_tiers in config/modes.yaml.",
        )
    return Finding("policy", Status.OK, "Every mode confirms tier 3 and never allows tier 4.")


def _models(facts: AuditFacts) -> Finding:
    if facts.models is None:
        return Finding("models", Status.SKIP, "Model files were not hashed (quick audit).")
    tampered = sorted(m.model for m in facts.models if not m.intact)
    if tampered:
        return Finding(
            "models",
            Status.FAIL,
            f"These models do not match their pinned hashes: {', '.join(tampered)}.",
            "Delete them and run orvane models download.",
        )
    restricted = sorted(
        f"{m.model} ({m.licence})" for m in facts.models if m.licence not in OPEN_LICENCES
    )
    if restricted:
        return Finding(
            "models",
            Status.WARN,
            f"These licences may restrict use: {', '.join(restricted)}.",
            "Read each licence before using Orvane commercially.",
        )
    return Finding("models", Status.OK, "Installed models match their hashes and open licences.")


def _safe_mode(facts: AuditFacts) -> Finding:
    if facts.safe_mode is None:
        return Finding("safe_mode", Status.SKIP, "The daemon was not asked about safe mode.")
    if facts.safe_mode:
        return Finding(
            "safe_mode",
            Status.WARN,
            "Safe mode is on: nothing but undo will run.",
            "Type orvane resume when it is safe to continue.",
        )
    return Finding("safe_mode", Status.OK, "Safe mode is off.")


def _outbox_orphans(facts: AuditFacts) -> Finding:
    if facts.outbox_orphans is None:
        return Finding("outbox_orphans", Status.SKIP, "The Outbox was not inspected.")
    if facts.outbox_orphans:
        return Finding(
            "outbox_orphans",
            Status.WARN,
            f"The Outbox holds {facts.outbox_orphans} item(s) no waiting action owns "
            "(from deletes whose record was forgotten).",
            "Look in the outbox folder of your Orvane data folder; remove what you do not need.",
        )
    return Finding(
        "outbox_orphans", Status.OK, "Everything in the Outbox belongs to a waiting action."
    )


def _local_services_exposed(facts: AuditFacts) -> Finding:
    """Warn, not fail: these are other programs' sockets, which Orvane only talks to."""
    name = "local_services_exposed"
    if facts.exposed_services is None:
        return Finding(name, Status.SKIP, "Which services listen beyond loopback is unknown.")
    if facts.exposed_services:
        return Finding(
            name,
            Status.WARN,
            "Services Orvane uses can be reached from other computers: "
            f"{', '.join(facts.exposed_services)}.",
            "Bind them to 127.0.0.1; for Ollama, set OLLAMA_HOST=127.0.0.1:11434 and remove "
            "OLLAMA_ORIGINS=*.",
        )
    return Finding(
        name, Status.OK, "The model runtime and search service listen on this computer only."
    )


def _runtime_models(facts: AuditFacts) -> Finding:
    name = "runtime_models"
    if facts.runtime_models is None:
        return Finding(name, Status.SKIP, "The model runtime could not be asked about its models.")
    changed = [m.name for m in facts.runtime_models if m.installed and m.pinned and not m.intact]
    if changed:
        return Finding(
            name,
            Status.FAIL,
            f"These models' weights changed since they were pinned: {', '.join(changed)}.",
            "If you updated them on purpose, run `orvane models pin`; otherwise re-pull them.",
        )
    missing = [m.name for m in facts.runtime_models if not m.installed]
    unpinned = [m.name for m in facts.runtime_models if m.installed and not m.pinned]
    restricted = [
        f"{m.name} ({m.licence})"
        for m in facts.runtime_models
        if m.installed and m.licence not in RUNTIME_LICENCES
    ]
    problems = [
        *(f"{n} is not installed" for n in missing),
        *(f"{n} is not pinned" for n in unpinned),
        *(f"{n} may restrict use" for n in restricted),
    ]
    if problems:
        return Finding(
            name,
            Status.WARN,
            "; ".join(problems) + ".",
            "Run `orvane models pin`, and read each restrictive licence before relying on it.",
        )
    return Finding(name, Status.OK, "The runtime's models match their pins.")


_CHECKS: Final[tuple[Callable[[AuditFacts], Finding], ...]] = (
    _not_root,
    _loopback_only,
    _private_data,
    _config_protected,
    _keys,
    _policy,
    _models,
    _safe_mode,
    _outbox_orphans,
    _local_services_exposed,
    _runtime_models,
)
