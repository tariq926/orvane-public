"""Wire the daemon's dependencies (ledger, reflex, tools, policy, models)."""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import httpx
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
from orvane.action.desktop_apps import AppCatalog, application_dirs
from orvane.action.ladder import Fallbacks
from orvane.action.opened_apps import SystemdOpenedApps
from orvane.action.ports import NoOpenedApps, OpenedApps
from orvane.action.registry import ToolRegistry, build_registry
from orvane.action.runner import ActionRunner
from orvane.cloud_router.gemini import GeminiBackend, Usage
from orvane.cloud_router.keys import CLOUD_KEY_ENTRY
from orvane.cloud_router.meter import CloudMeter
from orvane.cloud_router.router import CloudRouter
from orvane.cloud_router.settings import resolve_cloud_settings
from orvane.cognition.client import ModelClient
from orvane.cognition.ollama import OllamaHttpClient
from orvane.common.clock import SystemClock
from orvane.common.log import get_logger
from orvane.glassbox import egress_gate
from orvane.glassbox.approvals import ApprovalBook, CodeDisplay, Factor, SystemAuthenticator
from orvane.glassbox.egress_events import LedgerEgressRecorder
from orvane.glassbox.egress_gate import Purpose, Resolver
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
from orvane.kernel.keychain import SERVICE_NAME
from orvane.kernel.ledger import Ledger
from orvane.kernel.writer import EventWriter
from orvane.online.browser import BrowserGate, PlaywrightRenderer, browser_available
from orvane.online.reader import WebReader
from orvane.online.search import SEARCH_SETTINGS_FILENAME, SearchCache, load_search_settings
from orvane.online.searcher import WebSearcher
from orvane.reflex.matcher import Reflex
from orvane.reflex.packs import bundled_packs
from orvane.voice.macros import MacroConfigError, VoiceMacro, load_voice_macros
from orvane_daemon.approval_display import TerminalCodeDisplay
from orvane_daemon.auth import PasswordStore
from orvane_daemon.cognition_wiring import build_model_client
from orvane_daemon.conversation import Conversation
from orvane_daemon.desktop_approval import ApprovalOffers

_log = get_logger(__name__)
WEB_READ_TIMEOUT_S: Final = 20.0
WEB_CONNECT_TIMEOUT_S: Final = 10.0
SEARCH_TIMEOUT_S: Final = 15.0
CLOUD_TIMEOUT_S: Final = 60.0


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
    web_transport: httpx.AsyncBaseTransport | None = None
    """Replaces the network for web reads, in tests; it is gated all the same."""
    web_resolver: Resolver | None = None
    """Resolves host names for web reads, in tests; the system resolver by default."""
    search_transport: httpx.AsyncBaseTransport | None = None
    """Replaces the search service, in tests; it is gated all the same."""
    search_cache: SearchCache | None = None
    """Recent search results; a fresh one by default, or one with a test clock."""
    browser: bool = True
    """Render pages built by scripts in the read-only browser, when Playwright is installed."""
    cloud_transport: httpx.AsyncBaseTransport | None = None
    """Replaces the cloud model's API, in tests; it is gated all the same."""
    cloud_resolver: Resolver | None = None
    opened_apps: OpenedApps | None = None
    """The apps Orvane opened; by default from the user's systemd (tests pass a fake)."""
    app_dirs: tuple[Path, ...] | None = None
    """Where installed apps are listed from; by default `applications`, then the standard
    folders (`application_dirs`). Tests pass their own, so no machine's apps leak in."""
    """Resolves the cloud API's host, in tests; the system resolver by default."""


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
    web_reader: WebReader | None = None
    """Reads a web page through the egress gate and the quarantine; None without a model."""
    web_searcher: WebSearcher | None = None
    """Answers from web search; None without a model or without `config/search.yaml`."""
    cloud_router: CloudRouter | None = None
    """Decides per request whether the user's cloud model may plan; None when it is off."""
    cloud_client: ModelClient | None = None
    """The user's cloud model (Gemini), as a model client; None when the cloud is off."""
    cloud_backend: GeminiBackend | None = None
    """The cloud backend, kept so its connection is closed at shutdown."""
    conversation: Conversation = field(default_factory=lambda: Conversation(_wall_clock))
    """The current session's recent exchanges, so follow-ups are understood (U7-safe)."""
    app_catalog: AppCatalog | None = None
    """The installed apps, which the daemon refreshes in the background."""
    opened_apps: OpenedApps = field(default_factory=NoOpenedApps)
    """The apps Orvane opened, named to the planner so "close it" can be understood."""
    approval_windows: ApprovalOffers | None = None
    """Opens Orvane's approval window for each approval that waits; None without a desktop."""


def _wall_clock() -> datetime:
    return datetime.now(tz=UTC)


def _app_dirs(deps: ServiceDeps) -> tuple[Path, ...]:
    """Where apps are listed from: `app_dirs`, else `applications` and the standard folders."""
    if deps.app_dirs is not None:
        return deps.app_dirs
    standard = application_dirs(os.environ, home=deps.home)
    return tuple(dict.fromkeys((deps.applications, *standard)))


def _opened_apps() -> OpenedApps:
    """The user's systemd scopes, or none when there is no systemd to start apps in."""
    return SystemdOpenedApps() if shutil.which("systemctl") else NoOpenedApps()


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
    app_catalog = AppCatalog(_app_dirs(deps))
    notes = LocalNotesStore(deps.home / "Notes" / "orvane", trash=FreedesktopTrash(deps.trash))
    holding = LocalHoldingArea(
        deps.data_dir / "outbox", protected=(deps.data_dir, deps.config_dir), home=deps.home
    )
    builtins = BuiltinTools(
        folders,
        files,
        volume,
        apps,
        notes,
        deps.home,
        holding,
        app_names=app_catalog,
        opened=deps.opened_apps or _opened_apps(),
    )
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
    reflex = Reflex(trusted=bundled_packs(), apps=app_catalog)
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
        web_reader=_web_reader(deps, model_client, session=lambda: gateway.session),
        web_searcher=_web_searcher(deps, model_client, session=lambda: gateway.session),
        app_catalog=app_catalog,
        opened_apps=builtins.opened,
    )
    services.cloud_router, services.cloud_backend = _cloud(
        deps, model_client, session=lambda: gateway.session
    )
    if services.cloud_backend is not None and model_client is not None:
        settings = resolve_cloud_settings(deps.config_dir)
        services.cloud_client = model_client.with_backend(
            services.cloud_backend, model=settings.model
        )
    return services, http


def _web_reader(
    deps: ServiceDeps, model: ModelClient | None, *, session: Callable[[], SessionId]
) -> WebReader | None:
    """The web reader, recording each request in the Ledger; None without a model to read."""
    if model is None:
        return None
    recorder = LedgerEgressRecorder(EventWriter(deps.bus, actor="system"), session=session)
    client = egress_gate.async_client(
        Purpose.WEB_FETCH,
        transport=deps.web_transport,
        resolver=deps.web_resolver,
        follow_redirects=True,
        timeout=httpx.Timeout(WEB_READ_TIMEOUT_S, connect=WEB_CONNECT_TIMEOUT_S),
        recorder=recorder,
    )
    renderer = (
        PlaywrightRenderer(BrowserGate(resolver=deps.web_resolver, recorder=recorder))
        if deps.browser and browser_available()
        else None
    )
    return WebReader(client, model, renderer)


def _cloud(
    deps: ServiceDeps, local: ModelClient | None, *, session: Callable[[], SessionId]
) -> tuple[CloudRouter | None, GeminiBackend | None]:
    """The Cloud Router and its Gemini backend, or (None, None) when the cloud is off."""
    settings = resolve_cloud_settings(deps.config_dir)
    if not settings.enabled or local is None:
        return None, None
    meter = CloudMeter(
        deps.ledger, EventWriter(deps.bus, actor="system"), settings, session=session
    )

    def key() -> str:
        return deps.keychain.get_password(SERVICE_NAME, CLOUD_KEY_ENTRY) or ""

    router = CloudRouter(settings, meter, has_key=lambda: bool(key()))
    route = router.route_purpose
    client = egress_gate.async_client(
        route,
        transport=deps.cloud_transport,
        resolver=deps.cloud_resolver,
        timeout=httpx.Timeout(CLOUD_TIMEOUT_S, connect=WEB_CONNECT_TIMEOUT_S),
        recorder=LedgerEgressRecorder(EventWriter(deps.bus, actor="system"), session=session),
    )

    async def metered(usage: Usage) -> None:
        await meter.record(usage, route=route)

    return router, GeminiBackend(client, model=settings.model, api_key=key, on_usage=metered)


def _web_searcher(
    deps: ServiceDeps, model: ModelClient | None, *, session: Callable[[], SessionId]
) -> WebSearcher | None:
    """The web searcher, when there is a model and `config/search.yaml`; it records requests."""
    settings = load_search_settings(deps.config_dir / SEARCH_SETTINGS_FILENAME)
    if model is None or settings is None:
        return None
    client = egress_gate.async_client(
        Purpose.WEB_SEARCH,
        transport=deps.search_transport,
        timeout=httpx.Timeout(SEARCH_TIMEOUT_S, connect=WEB_CONNECT_TIMEOUT_S),
        recorder=LedgerEgressRecorder(EventWriter(deps.bus, actor="system"), session=session),
    )
    return WebSearcher(client, model, settings, deps.search_cache or SearchCache())


def _load_macros(path: Path) -> tuple[VoiceMacro, ...]:
    """Load voice macros when present; missing file means none."""
    if not path.is_file():
        return ()
    try:
        return load_voice_macros(path)
    except MacroConfigError as err:
        _log.warning("voice.macros_unavailable", reason=type(err).__name__)
        return ()
