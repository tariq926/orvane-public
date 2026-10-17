"""Wire the daemon's dependencies (ledger, reflex, tools, policy, models)."""

from __future__ import annotations

import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

import keyring

from orvane.action.adapters import (
    DesktopAppLauncher,
    FreedesktopTrash,
    GioAppLauncher,
    LocalFileStore,
    LocalFolderStore,
    LocalHoldingArea,
    LocalNotesStore,
    ProcProcessProbe,
    PulseVolumeControl,
    WirePlumberVolumeControl,
)
from orvane.action.builtins import BuiltinTools
from orvane.action.desktop_apps import load_desktop_apps
from orvane.action.ladder import Fallbacks
from orvane.action.registry import ToolRegistry, build_registry
from orvane.action.runner import ActionRunner
from orvane.cognition.client import ModelClient
from orvane.cognition.ollama import OllamaHttpClient
from orvane.common.clock import SystemClock
from orvane.common.log import get_logger
from orvane.glassbox.approvals import ApprovalBook, CodeDisplay, Factor, SystemAuthenticator
from orvane.glassbox.flow_policy import FlowPolicy, shipped_flow_policy
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.modes import ModesConfig
from orvane.glassbox.policy import PolicyEngine
from orvane.glassbox.safety import Brake, KillSwitch
from orvane.glassbox.self_audit import Status
from orvane.glassbox.spending import SPENDING_CONFIG_FILENAME, SpendingConfig, SpendingGuard
from orvane.glassbox.tokens import TokenStore
from orvane.glassbox.undo import UndoHistory
from orvane.kernel.bus import EventBus
from orvane.kernel.events import SessionId
from orvane.kernel.ledger import Ledger
from orvane.kernel.writer import EventWriter
from orvane.reflex.matcher import Reflex
from orvane.reflex.packs import bundled_packs
from orvane.voice.macros import MacroConfigError, VoiceMacro, load_voice_macros
from orvane_daemon.approval_display import TerminalCodeDisplay
from orvane_daemon.auth import PasswordStore
from orvane_daemon.cognition_wiring import build_model_client

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ServiceDeps:
    """Inputs required to construct daemon services."""

    config_dir: Path
    home: Path
    applications: Path
    bus: EventBus
    ledger: Ledger
    session: SessionId
    data_dir: Path
    trash: Path
    model_client: ModelClient | None = None
    code_display: CodeDisplay = field(default_factory=lambda: TerminalCodeDisplay(sys.stdout))
    """Where tier 3 approval codes are shown: the daemon's terminal, and nowhere else."""
    keychain: PasswordStore = field(default_factory=lambda: keyring)
    """The OS keychain; the self-audit asks it only whether Orvane's entries exist."""
    system_auth: SystemAuthenticator | None = None
    """The polkit password dialog, when its policy is installed; it then replaces the code."""


@dataclass(slots=True)
class DaemonServices:
    """Handles the daemon exposes through its API."""

    gateway: ActionGateway
    kill_switch: KillSwitch
    reflex: Reflex
    modes: ModesConfig
    mode_name: str
    home: Path
    bus: EventBus
    ledger: Ledger
    session: SessionId
    model_client: ModelClient | None
    data_dir: Path
    registry: ToolRegistry
    macros: tuple[VoiceMacro, ...]
    config_dir: Path
    keychain: PasswordStore
    """Read by the self-audit for which entries exist, never their values."""
    audit_status: Status = Status.SKIP
    """The last self-audit's result: the health badge."""
    flow_policy: FlowPolicy = field(default_factory=shipped_flow_policy)
    """Where untrusted values may go (U7); loaded once, from the policy shipped with the code."""


def _fallbacks(applications: Path) -> Fallbacks:
    """The installed second methods (U4 ladder): `wpctl` for volume, `gio launch` for apps."""
    return Fallbacks(
        volume=("wpctl", WirePlumberVolumeControl()) if shutil.which("wpctl") else None,
        apps=("gio", GioAppLauncher(applications)) if shutil.which("gio") else None,
    )


def build_services(deps: ServiceDeps) -> tuple[DaemonServices, OllamaHttpClient | None]:
    """Construct tool, policy, reflex and optional model services."""
    modes = ModesConfig.load(deps.config_dir / "modes.yaml")
    folders = LocalFolderStore()
    files = LocalFileStore()
    volume = PulseVolumeControl()
    apps = DesktopAppLauncher(deps.applications)
    notes = LocalNotesStore(deps.home / "Notes" / "orvane", trash=FreedesktopTrash(deps.trash))
    holding = LocalHoldingArea(
        deps.data_dir / "outbox", protected=(deps.data_dir, deps.config_dir), home=deps.home
    )
    builtins = BuiltinTools(folders, files, volume, apps, notes, deps.home, holding)
    registry = build_registry(
        builtins, processes=ProcProcessProbe(), fallbacks=_fallbacks(deps.applications)
    )
    runner = ActionRunner(registry)
    mode_name = "default"
    gateway = ActionGateway(
        registry=registry,
        runner=runner,
        policy=PolicyEngine(),
        tokens=TokenStore(),
        mode=modes.get(mode_name),
        writer=EventWriter(deps.bus, actor="user"),
        session=deps.session,
        history=UndoHistory(deps.ledger),
        brake=Brake(deps.ledger),
        approvals=ApprovalBook(
            deps.code_display,
            strong=Factor.CODE if deps.system_auth is None else Factor.SYSTEM,
        ),
        system_auth=deps.system_auth,
        home=deps.home,
        spending=SpendingGuard(
            SpendingConfig.load(deps.config_dir / SPENDING_CONFIG_FILENAME),
            deps.ledger,
            clock=SystemClock(),
        ),
    )
    kill_switch = KillSwitch(
        gateway, writer=EventWriter(deps.bus, actor="user"), session=lambda: gateway.session
    )
    reflex = Reflex(trusted=bundled_packs(), apps=load_desktop_apps())
    macros = _load_macros(deps.config_dir / "voice-macros.yaml")
    http: OllamaHttpClient | None
    if deps.model_client is not None:
        model_client: ModelClient | None = deps.model_client
        http = None
    else:
        model_client, http = build_model_client(deps.config_dir, deps.bus)
    services = DaemonServices(
        gateway=gateway,
        kill_switch=kill_switch,
        reflex=reflex,
        modes=modes,
        mode_name=mode_name,
        home=deps.home,
        bus=deps.bus,
        ledger=deps.ledger,
        session=deps.session,
        model_client=model_client,
        data_dir=deps.data_dir,
        registry=registry,
        macros=macros,
        config_dir=deps.config_dir,
        keychain=deps.keychain,
    )
    return services, http


def _load_macros(path: Path) -> tuple[VoiceMacro, ...]:
    """Load voice macros when present; missing file means none."""
    if not path.is_file():
        return ()
    try:
        return load_voice_macros(path)
    except MacroConfigError as err:
        _log.warning("voice.macros_unavailable", reason=type(err).__name__)
        return ()
