"""Fakes for the action plane's OS ports, and a Phase 1 gateway built on them.

Each fake really performs its effect (on a temporary directory or in memory) unless told to
`skip_effect`, which makes it report success without doing anything: the silent failure that
verified execution exists to catch.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from orvane.action.builtins import BuiltinTools
from orvane.action.manifest import ToolManifest
from orvane.action.ports import LaunchReceipt
from orvane.action.registry import ToolRegistry, build_registry, load_manifests
from orvane.action.runner import ActionRunner
from orvane.action.typing import TextTyper
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.policy import PolicyEngine
from orvane.glassbox.tokens import TokenStore
from orvane.glassbox.undo import UndoHistory
from orvane.kernel.bus import EventBus
from orvane.kernel.events import SessionId
from orvane.kernel.ledger import Ledger
from orvane.kernel.risk import RiskTier
from orvane.kernel.writer import EventWriter

TEST_SESSION = SessionId("ses_test")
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
    _last_audible: int = 50

    def get_percent(self) -> int:
        return 0 if self.muted else self.level

    def set_percent(self, level: int) -> None:
        if self.skip_effect:
            return
        self.muted = False
        if level > 0:
            self._last_audible = level
        self.level = level

    def is_muted(self) -> bool:
        return self.muted

    def set_muted(self, muted: bool) -> None:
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
    programs: frozenset[str] = frozenset({"firefox-esr"})
    launched: list[str] = field(default_factory=list)

    def launch(self, app_id: str) -> LaunchReceipt:
        self.launched.append(app_id)
        if not self.skip_effect:
            self.processes.running_programs |= self.programs
        return LaunchReceipt(desktop_entry=app_id, programs=self.programs)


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


class SilentTyper:
    """Accepts any text and types nothing."""

    async def type_text(self, text: str) -> None:
        return None


async def no_wait(_seconds: float) -> None:
    """Stands in for `asyncio.sleep` so polling postconditions run without real time."""


@dataclass
class Phase1Ports:
    """Every port the Phase 1 tools use, as fakes."""

    home: Path
    folders: FakeFolders = field(default_factory=FakeFolders)
    files: FakeFiles = field(default_factory=FakeFiles)
    volume: FakeVolume = field(default_factory=FakeVolume)
    processes: FakeProcesses = field(default_factory=FakeProcesses)
    typer: TextTyper = field(default_factory=SilentTyper)
    apps: FakeApps = field(init=False)
    notes: FakeNotes = field(init=False)

    def __post_init__(self) -> None:
        self.apps = FakeApps(self.processes)
        self.notes = FakeNotes(self.home / "Notes")

    def skip_every_effect(self) -> None:
        """Make every port report success without doing anything."""
        for port in (self.folders, self.files, self.volume, self.apps, self.notes):
            port.skip_effect = True

    def registry(
        self, retier: Callable[[ToolManifest], ToolManifest] | None = None
    ) -> ToolRegistry:
        """The Phase 1 registry on these ports, with manifests optionally re-tiered."""
        builtins = BuiltinTools(
            self.folders, self.files, self.volume, self.apps, self.notes, home=self.home
        )
        registry = build_registry(
            builtins, typer=self.typer, processes=self.processes, sleep=no_wait
        )
        if retier is None:
            return registry
        manifests: Sequence[ToolManifest] = tuple(retier(m) for m in load_manifests())
        return ToolRegistry(
            manifests,
            {m.id: registry.handler(m.id) for m in manifests},
            {m.id: registry.postcondition(m.id) for m in manifests},
        )

    def gateway(
        self,
        ledger: Ledger,
        *,
        mode: ModeDefinition = PHASE1_MODE,
        retier: Callable[[ToolManifest], ToolManifest] | None = None,
        session: SessionId = TEST_SESSION,
    ) -> ActionGateway:
        """A gateway over these ports, recording to `ledger`, with a fresh token store.

        Each call builds its own undo history, as a restarted daemon would.
        """
        registry = self.registry(retier)
        return ActionGateway(
            registry=registry,
            runner=ActionRunner(registry),
            policy=PolicyEngine(),
            tokens=TokenStore(),
            mode=mode,
            writer=EventWriter(EventBus(ledger), actor="user"),
            session=session,
            history=UndoHistory(ledger),
        )


def retier(tool: str, risk: RiskTier) -> Callable[[ToolManifest], ToolManifest]:
    """Return a manifest transform that gives `tool` the tier `risk`."""

    def apply(manifest: ToolManifest) -> ToolManifest:
        return manifest.model_copy(update={"risk": risk}) if manifest.id == tool else manifest

    return apply
