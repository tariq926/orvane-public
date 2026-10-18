"""Fakes for the action plane's OS ports, and a Phase 1 gateway built on them.

Each fake really performs its effect (on a temporary directory or in memory) unless told to
`skip_effect`, which makes it report success without doing anything: the silent failure that
verified execution exists to catch.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from orvane.action.adapters import LocalHoldingArea
from orvane.action.builtins import BuiltinTools
from orvane.action.ladder import Fallbacks, ToolMethod
from orvane.action.manifest import ToolManifest
from orvane.action.ports import LaunchReceipt, OpenedApp
from orvane.action.postconditions import PendingCheck
from orvane.action.registry import ToolRegistry, build_registry, load_manifests
from orvane.action.runner import ActionRunner
from orvane.action.types import Args, ToolEffect
from orvane.action.typing import TextTyper
from orvane.common.clock import Clock, SystemClock
from orvane.glassbox.approvals import ApprovalBook, ApprovalCard, Factor
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.policy import PolicyEngine
from orvane.glassbox.public_tools import PUBLIC_TOOLS
from orvane.glassbox.safety import Brake
from orvane.glassbox.spending import NO_BUDGET, SpendingConfig, SpendingGuard
from orvane.glassbox.tokens import TokenStore
from orvane.glassbox.undo import UndoHistory, UndoProjection
from orvane.kernel.bus import EventBus
from orvane.kernel.events import SessionId
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import RiskTier
from orvane.kernel.writer import EventWriter

TEST_SESSION = SessionId("ses_test")
HOLD_S = 10.0
PHASE1_MODE = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL)
)


@dataclass
class FakeFolders:
    """Creates and removes real folders."""

    skip_effect: bool = False
    created: list[Path] = field(default_factory=list)

    def create_folder(self, path: Path) -> None:
        if not self.skip_effect:
            path.mkdir(parents=True, exist_ok=True)
        self.created.append(path)

    def remove_folder(self, path: Path) -> None:
        if not self.skip_effect:
            path.rmdir()


@dataclass
class FakeFiles:
    """Moves real files with an atomic rename."""

    skip_effect: bool = False
    copy_instead: bool = False
    """Write a copy and delete the source: the destination is a different filesystem object."""

    def move(self, source: Path, destination: Path) -> None:
        if self.skip_effect:
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        if self.copy_instead:
            destination.write_bytes(source.read_bytes())
            source.unlink()
            return
        source.rename(destination)


@dataclass
class FakeVolume:
    """An in-memory mixer with PipeWire's mute semantics."""

    level: int = 50
    muted: bool = False
    skip_effect: bool = False
    broken: bool = False
    """Every call fails, as when the mixer's command is missing."""
    calls: int = 0
    _last_audible: int = 50

    def get_percent(self) -> int:
        self._use()
        return 0 if self.muted else self.level

    def set_percent(self, level: int) -> None:
        self._use()
        if self.skip_effect:
            return
        self.muted = False
        if level > 0:
            self._last_audible = level
        self.level = level

    def is_muted(self) -> bool:
        self._use()
        return self.muted

    def set_muted(self, muted: bool) -> None:
        self._use()
        if self.skip_effect:
            return
        if muted:
            if self.level > 0:
                self._last_audible = self.level
            self.muted = True
            self.level = 0
            return
        self.muted = False
        self.level = self._last_audible

    def _use(self) -> None:
        self.calls += 1
        if self.broken:
            raise OSError("the mixer command is not installed")


@dataclass
class FakeProcesses:
    """A process table; launching an app adds its program unless the launch silently fails."""

    running_programs: set[str] = field(default_factory=set)
    probes: int = 0

    def running(self, programs: frozenset[str]) -> bool:
        self.probes += 1
        return bool(programs & self.running_programs)


@dataclass
class FakeApps:
    """Launches apps into `processes`; `programs` names what each launch runs."""

    processes: FakeProcesses
    skip_effect: bool = False
    broken: bool = False
    """Every launch fails, as when the launcher command is missing."""
    programs: frozenset[str] = frozenset({"firefox-esr"})
    launched: list[str] = field(default_factory=list)

    def launch(self, app_id: str) -> LaunchReceipt:
        if self.broken:
            raise OSError("the launcher is not installed")
        self.launched.append(app_id)
        if not self.skip_effect:
            self.processes.running_programs |= self.programs
        return LaunchReceipt(desktop_entry=app_id, programs=self.programs)


@dataclass
class FakeOpenedApps:
    """The apps Orvane opened, as scopes; with `skip_effect` an app asked to close stays open."""

    apps: list[OpenedApp] = field(default_factory=list)
    skip_effect: bool = False
    asked: list[str] = field(default_factory=list)

    def running(self) -> tuple[OpenedApp, ...]:
        return tuple(self.apps)

    def ask_to_close(self, unit: str, /) -> None:
        self.asked.append(unit)
        if not self.skip_effect:
            self.apps = [app for app in self.apps if app.unit != unit]

    def is_running(self, unit: str, /) -> bool:
        return any(app.unit == unit for app in self.apps)


@dataclass
class FakeNotes:
    """Writes notes as real files under `root` and discards them into `root.parent / "Trash"`."""

    root: Path
    skip_effect: bool = False

    def append(self, title: str, body: str) -> Path:
        path = self.root / f"{title}.md"
        if not self.skip_effect:
            self.root.mkdir(parents=True, exist_ok=True)
            path.write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
        return path

    def discard(self, path: Path) -> Path:
        trashed = self.root.parent / "Trash" / path.name
        if not self.skip_effect:
            trashed.parent.mkdir(parents=True, exist_ok=True)
            path.rename(trashed)
        return trashed


@dataclass
class FakeHolding:
    """The real holding area under `home/.orvane/outbox`, which can be told to skip its effect."""

    home: Path
    skip_effect: bool = False
    refuse: OSError | None = None
    """Raised by every hold, as the real area does for a protected or unholdable path."""
    area: LocalHoldingArea = field(init=False)

    def __post_init__(self) -> None:
        self.area = LocalHoldingArea(
            self.home / ".orvane" / "outbox", protected=(self.home / ".orvane",)
        )

    def hold(self, path: Path) -> Path:
        if self.refuse is not None:
            raise self.refuse
        if self.skip_effect:
            return self.area.root / "skipped" / path.name
        return self.area.hold(path)

    def release(self, held: Path, original: Path) -> None:
        if not self.skip_effect:
            self.area.release(held, original)

    def purge(self, held: Path) -> None:
        if not self.skip_effect:
            self.area.purge(held)


class HandFiredTimer:
    """Stands in for `asyncio.sleep` in the Outbox: every wait ends only when `fire` is called."""

    def __init__(self) -> None:
        self._waiting: list[asyncio.Future[None]] = []

    async def __call__(self, _seconds: float) -> None:
        waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._waiting.append(waiter)
        await waiter

    async def waiting(self) -> int:
        """How many countdowns are running, once those just started have begun to wait."""
        await asyncio.sleep(0)
        return sum(not waiter.done() for waiter in self._waiting)

    async def fire(self) -> None:
        """End every running countdown, including ones started just before this call."""
        await asyncio.sleep(0)  # a countdown task created a moment ago has not reached its wait
        for waiter in self._waiting:
            if not waiter.done():
                waiter.set_result(None)
        self._waiting.clear()


@dataclass
class FakeScreen:
    """Stands in for the daemon terminal: remembers each approval code it was shown."""

    codes: list[str] = field(default_factory=list)

    def show(self, card: ApprovalCard, code: str) -> None:
        self.codes.append(code)


@dataclass
class FakeSystemPassword:
    """Stands in for the polkit dialog: answers each authentication from `answers`, in turn."""

    answers: list[bool] = field(default_factory=lambda: [True])
    asked: list[ApprovalCard] = field(default_factory=list)

    async def authenticate(self, card: ApprovalCard, *, timeout_s: float) -> bool:
        self.asked.append(card)
        return self.answers.pop(0)


class SilentTyper:
    """Accepts any text and types nothing."""

    async def type_text(self, text: str) -> None:
        return None


async def no_wait(_seconds: float) -> None:
    """Stands in for `asyncio.sleep` so polling postconditions run without real time."""


NO_SPENDING = SpendingConfig.model_validate(NO_BUDGET)
SYSTEM_CLOCK = SystemClock()
PAID_TOOLS = frozenset({"test.lookup", "test.buy"})
_PAID_MANIFESTS = (
    ToolManifest.model_validate(
        {
            "id": "test.lookup",
            "description": "A paid lookup, for spending tests.",
            "risk": 1,
            "reversibility": "R0",
            "postcondition": "the lookup returned",
            "spend": {"kind": "metered", "currency": "USD", "unit_cost_minor": 25},
            "arguments": {},
        }
    ),
    ToolManifest.model_validate(
        {
            "id": "test.buy",
            "description": "A purchase, for spending tests.",
            "risk": 2,
            "reversibility": "R3",
            "postcondition": "the purchase went through",
            "spend": {"kind": "payment", "currency": "USD", "amount_arg": "amount_minor"},
            "arguments": {"item": "text", "amount_minor": "payment"},
        }
    ),
)


@dataclass
class Phase1Ports:
    """Every port the Phase 1 tools use, as fakes."""

    home: Path
    folders: FakeFolders = field(default_factory=FakeFolders)
    files: FakeFiles = field(default_factory=FakeFiles)
    volume: FakeVolume = field(default_factory=FakeVolume)
    processes: FakeProcesses = field(default_factory=FakeProcesses)
    typer: TextTyper = field(default_factory=SilentTyper)
    timer: HandFiredTimer = field(default_factory=HandFiredTimer)
    screen: FakeScreen = field(default_factory=FakeScreen)
    fallbacks: Fallbacks = field(default_factory=Fallbacks)
    """Second methods for volume and apps (U4 ladder); none by default."""
    apps: FakeApps = field(init=False)
    opened: FakeOpenedApps = field(default_factory=FakeOpenedApps)
    notes: FakeNotes = field(init=False)
    holding: FakeHolding = field(init=False)

    def __post_init__(self) -> None:
        self.apps = FakeApps(self.processes)
        self.notes = FakeNotes(self.home / "Notes")
        self.holding = FakeHolding(self.home)

    def skip_every_effect(self) -> None:
        """Make every port report success without doing anything."""
        ports = (self.folders, self.files, self.volume, self.apps, self.opened, self.notes)
        for port in (*ports, self.holding):
            port.skip_effect = True

    def registry(
        self, retier: Callable[[ToolManifest], ToolManifest] | None = None
    ) -> ToolRegistry:
        """The Phase 1 registry on these ports, with manifests optionally re-tiered."""
        builtins = BuiltinTools(
            self.folders,
            self.files,
            self.volume,
            self.apps,
            self.notes,
            home=self.home,
            holding=self.holding,
            opened=self.opened,
        )
        registry = build_registry(
            builtins,
            typer=self.typer,
            processes=self.processes,
            sleep=no_wait,
            fallbacks=self.fallbacks,
        )
        if retier is None:
            return registry
        manifests: Sequence[ToolManifest] = tuple(retier(m) for m in load_manifests())
        return ToolRegistry(
            manifests,
            {m.id: registry.handler(m.id) for m in manifests},
            {m.id: registry.postcondition(m.id) for m in manifests},
            {m.id: registry.admission(m.id) for m in manifests},
            {m.id: _alternates(registry, m.id) for m in manifests},
        )

    def gateway(  # noqa: PLR0913 - a test builder; every option but the Ledger has a default
        self,
        ledger: Ledger,
        *,
        mode: ModeDefinition = PHASE1_MODE,
        retier: Callable[[ToolManifest], ToolManifest] | None = None,
        session: SessionId = TEST_SESSION,
        spending: SpendingConfig = NO_SPENDING,
        clock: Clock = SYSTEM_CLOCK,
        paid: bool = False,
        system_password: FakeSystemPassword | None = None,
    ) -> ActionGateway:
        """A gateway over these ports, recording to `ledger`, with a fresh token store.

        Each call builds its own undo history, as a restarted daemon would. With `paid`, two
        tools that spend money are added: `test.lookup` (metered) and `test.buy` (a payment).
        With `system_password`, the strong factor is the system password instead of the code.
        """
        registry = self.registry(retier)
        public = PUBLIC_TOOLS
        if paid:
            registry = _with_paid_tools(registry)
            public = PUBLIC_TOOLS | PAID_TOOLS
        return ActionGateway(
            registry=registry,
            runner=ActionRunner(registry),
            policy=PolicyEngine(),
            tokens=TokenStore(),
            mode=mode,
            writer=EventWriter(EventBus(ledger), actor="user"),
            session=session,
            history=UndoHistory(ledger, projection=lambda: UndoProjection(public_tools=public)),
            brake=Brake(ledger),
            approvals=ApprovalBook(
                self.screen, strong=Factor.SYSTEM if system_password else Factor.CODE
            ),
            system_auth=system_password,
            home=self.home,
            spending=SpendingGuard(spending, ledger, clock=clock),
            hold_s=HOLD_S,
            sleep=self.timer,
            public_tools=public,
        )


def _alternates(registry: ToolRegistry, tool: str) -> tuple[ToolMethod, ...]:
    return tuple(way for way in registry.methods(tool) if way is not None)


def retier(tool: str, risk: RiskTier) -> Callable[[ToolManifest], ToolManifest]:
    """Return a manifest transform that gives `tool` the tier `risk`."""

    def apply(manifest: ToolManifest) -> ToolManifest:
        return manifest.model_copy(update={"risk": risk}) if manifest.id == tool else manifest

    return apply


async def _paid(_args: Args) -> ToolEffect:
    return ToolEffect({"ok": True})


async def _admit_anything(_args: Args) -> None:
    """The paid test tools take any arguments."""


class _Holds:
    """A postcondition that holds: the paid test tools have no effect to check."""

    async def prepare(self, args: Args) -> PendingCheck:
        return self

    async def confirm(self, result: Mapping[str, object]) -> None:
        return None


def _with_paid_tools(registry: ToolRegistry) -> ToolRegistry:
    manifests = (*(registry.manifest(tool) for tool in sorted(registry.tool_ids)), *_PAID_MANIFESTS)
    handlers = {m.id: registry.handler(m.id) for m in manifests if m.id not in PAID_TOOLS}
    postconditions = {
        m.id: registry.postcondition(m.id) for m in manifests if m.id not in PAID_TOOLS
    }
    admissions = {m.id: registry.admission(m.id) for m in manifests if m.id not in PAID_TOOLS}
    for manifest in _PAID_MANIFESTS:
        handlers[manifest.id] = _paid
        postconditions[manifest.id] = _Holds()
        admissions[manifest.id] = _admit_anything
    return ToolRegistry(manifests, handlers, postconditions, admissions)
