"""The five Phase 1 tools and undo."""

from pathlib import Path

import pytest

from orvane.action.builtins import BuiltinTools
from orvane.action.errors import UndoError
from orvane.action.registry import ToolRegistry, load_manifests
from orvane.action.runner import ActionRunner
from orvane.action.types import ToolInvocation
from orvane.glassbox.errors import ConfirmationRequiredError, PolicyDeniedError
from orvane.glassbox.gateway import ActionGateway, ActionJournal
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.policy import PolicyEngine
from orvane.glassbox.tokens import TokenStore
from orvane.kernel.risk import Reversibility, RiskTier

PHASE1_MODE = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL)
)
CONFIRMING_MODE = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
    confirm_tiers=(RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
)
UNDO = ToolInvocation("__undo__", {})
CREATE = ToolInvocation("files.create_folder", {"path": "Orvane Test"})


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


def build_gateway(
    home: Path,
    *,
    mode: ModeDefinition = PHASE1_MODE,
    compensation_risk: RiskTier | None = None,
) -> ActionGateway:
    """The Phase 1 tools behind a gateway; `compensation_risk` re-tiers the folder undo tool."""
    folders = FakeFolders()
    volume = FakeVolume()
    builtins = BuiltinTools(folders, FakeFiles(), volume, FakeApps(), FakeNotes(), home=home)
    manifests = tuple(
        manifest.model_copy(update={"risk": compensation_risk})
        if compensation_risk is not None and manifest.id == "files.remove_empty_folder"
        else manifest
        for manifest in load_manifests()
    )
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
    return ActionGateway(
        registry=registry,
        runner=runner,
        policy=PolicyEngine(),
        tokens=TokenStore(),
        mode=mode,
        journal=ActionJournal(),
    )


@pytest.fixture
def gateway(tmp_path: Path) -> ActionGateway:
    return build_gateway(tmp_path)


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


# Undo is confirmed by asking for it, except where a tier 3 action would need a second factor


@pytest.mark.asyncio
async def test_asking_to_undo_confirms_an_impactful_compensation(tmp_path: Path) -> None:
    gateway = build_gateway(tmp_path, mode=CONFIRMING_MODE, compensation_risk=RiskTier.IMPACTFUL)
    await gateway.execute(CREATE, principal="user:voice")

    await gateway.execute(UNDO, principal="user:voice")

    assert not (tmp_path / "Orvane Test").exists()


@pytest.mark.asyncio
async def test_an_unconfirmed_undo_never_runs_a_tier_3_compensation(tmp_path: Path) -> None:
    gateway = build_gateway(tmp_path, mode=CONFIRMING_MODE, compensation_risk=RiskTier.DESTRUCTIVE)
    await gateway.execute(CREATE, principal="user:voice")

    with pytest.raises(ConfirmationRequiredError):
        await gateway.execute(UNDO, principal="user:voice")

    assert (tmp_path / "Orvane Test").is_dir()


@pytest.mark.asyncio
async def test_a_refused_undo_stays_available_until_it_is_confirmed(tmp_path: Path) -> None:
    gateway = build_gateway(tmp_path, mode=CONFIRMING_MODE, compensation_risk=RiskTier.DESTRUCTIVE)
    await gateway.execute(CREATE, principal="user:local")
    with pytest.raises(ConfirmationRequiredError):
        await gateway.execute(UNDO, principal="user:local")

    await gateway.execute(ToolInvocation("__undo__", {}, confirmed=True), principal="user:local")

    assert not (tmp_path / "Orvane Test").exists()
    with pytest.raises(UndoError):
        await gateway.execute(UNDO, principal="user:local")


@pytest.mark.asyncio
async def test_undo_with_nothing_to_undo_is_an_error(gateway: ActionGateway) -> None:
    with pytest.raises(UndoError):
        await gateway.execute(UNDO, principal="test")
