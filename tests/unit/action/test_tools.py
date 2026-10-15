"""The five Phase 1 tools and undo."""

from pathlib import Path

import pytest

from orvane.action.builtins import BuiltinTools
from orvane.action.registry import ToolRegistry, load_manifests
from orvane.action.runner import ActionRunner
from orvane.action.types import ToolInvocation
from orvane.glassbox.errors import PolicyDeniedError
from orvane.glassbox.gateway import ActionGateway, ActionJournal
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.policy import PolicyEngine
from orvane.glassbox.tokens import TokenStore
from orvane.kernel.risk import Reversibility, RiskTier


class FakeFolders:
    def __init__(self) -> None:
        self.created: list[Path] = []

    def create_folder(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        self.created.append(path)

    def remove_folder(self, path: Path) -> None:
        path.rmdir()


class FakeFiles:
    def move(self, source: Path, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.rename(destination)


class FakeVolume:
    def __init__(self) -> None:
        self.level = 50
        self.muted = False
        self._last_audible = 50

    def get_percent(self) -> int:
        return 0 if self.muted else self.level

    def set_percent(self, level: int) -> None:
        self.muted = False
        if level > 0:
            self._last_audible = level
        self.level = level

    def is_muted(self) -> bool:
        return self.muted

    def set_muted(self, muted: bool) -> None:
        if muted:
            if self.level > 0:
                self._last_audible = self.level
            self.muted = True
            self.level = 0
            return
        self.muted = False
        self.level = self._last_audible


class FakeApps:
    def __init__(self) -> None:
        self.launched: list[str] = []

    def launch(self, app_id: str) -> None:
        self.launched.append(app_id)


class FakeNotes:
    def append(self, title: str, body: str) -> Path:
        return Path(f"/notes/{title}.md")


@pytest.fixture
def gateway(tmp_path: Path) -> ActionGateway:
    home = tmp_path
    folders = FakeFolders()
    volume = FakeVolume()
    builtins = BuiltinTools(folders, FakeFiles(), volume, FakeApps(), FakeNotes(), home=home)
    manifests = load_manifests()
    handlers = {
        "files.create_folder": builtins.files_create_folder,
        "files.remove_empty_folder": builtins.files_remove_empty_folder,
        "files.move": builtins.files_move,
        "system.set_volume": builtins.system_set_volume,
        "apps.open": builtins.apps_open,
        "notes.create": builtins.notes_create,
    }
    registry = ToolRegistry(manifests, handlers)
    runner = ActionRunner(registry, volume)
    mode = ModeDefinition(allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL))
    return ActionGateway(
        registry=registry,
        runner=runner,
        policy=PolicyEngine(),
        tokens=TokenStore(),
        mode=mode,
        journal=ActionJournal(),
    )


@pytest.mark.asyncio
async def test_create_folder_and_undo(gateway: ActionGateway, tmp_path: Path) -> None:
    target = tmp_path / "Orvane Test"
    outcome = await gateway.execute(
        ToolInvocation("files.create_folder", {"path": "Orvane Test"}),
        principal="test",
    )
    assert target.is_dir()
    assert outcome.manifest.reversibility is Reversibility.REVERSIBLE
    undo_outcome = await gateway.execute(ToolInvocation("__undo__", {}), principal="test")
    assert undo_outcome is not None
    assert not target.exists()


@pytest.mark.asyncio
async def test_set_volume(gateway: ActionGateway) -> None:
    await gateway.execute(ToolInvocation("system.set_volume", {"level": 40}), principal="test")
    assert gateway.runner.volume.get_percent() == 40


@pytest.mark.asyncio
async def test_internal_tools_cannot_be_invoked_directly(gateway: ActionGateway) -> None:
    with pytest.raises(PolicyDeniedError):
        await gateway.execute(
            ToolInvocation("files.remove_empty_folder", {"path": "x"}),
            principal="test",
        )
