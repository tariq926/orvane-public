"""The Phase 1 tools behind the gateway: verified execution, rollback and undo."""

from pathlib import Path

import pytest
from fakes.actions import Phase1Ports, retier

from orvane.action.errors import ActionNotVerifiedError, UndoError
from orvane.action.types import Rollback, ToolInvocation
from orvane.glassbox.errors import ConfirmationRequiredError, PolicyDeniedError
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.modes import ModeDefinition
from orvane.kernel.risk import Reversibility, RiskTier

CONFIRMING_MODE = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
    confirm_tiers=(RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
)
UNDO = ToolInvocation("__undo__", {})
CREATE = ToolInvocation("files.create_folder", {"path": "Orvane Test"})
MOVE = ToolInvocation("files.move", {"source": "a.txt", "destination": "b.txt"})


@pytest.fixture
def ports(tmp_path: Path) -> Phase1Ports:
    return Phase1Ports(home=tmp_path)


@pytest.fixture
def gateway(ports: Phase1Ports) -> ActionGateway:
    return ports.gateway()


async def test_create_folder_and_undo(gateway: ActionGateway, tmp_path: Path) -> None:
    target = tmp_path / "Orvane Test"
    outcome = await gateway.execute(CREATE, principal="test")
    assert target.is_dir()
    assert outcome.manifest.reversibility is Reversibility.REVERSIBLE

    await gateway.execute(UNDO, principal="test")

    assert not target.exists()


async def test_set_volume(gateway: ActionGateway, ports: Phase1Ports) -> None:
    await gateway.execute(ToolInvocation("system.set_volume", {"level": 40}), principal="test")

    assert ports.volume.get_percent() == 40


async def test_internal_tools_cannot_be_invoked_directly(gateway: ActionGateway) -> None:
    with pytest.raises(PolicyDeniedError):
        await gateway.execute(
            ToolInvocation("files.remove_empty_folder", {"path": "x"}),
            principal="test",
        )


# Undo is confirmed by asking for it, except where a tier 3 action would need a second factor


async def test_asking_to_undo_confirms_an_impactful_compensation(
    ports: Phase1Ports, tmp_path: Path
) -> None:
    gateway = ports.gateway(
        mode=CONFIRMING_MODE, retier=retier("files.remove_empty_folder", RiskTier.IMPACTFUL)
    )
    await gateway.execute(CREATE, principal="user:voice")

    await gateway.execute(UNDO, principal="user:voice")

    assert not (tmp_path / "Orvane Test").exists()


async def test_an_unconfirmed_undo_never_runs_a_tier_3_compensation(
    ports: Phase1Ports, tmp_path: Path
) -> None:
    gateway = ports.gateway(
        mode=CONFIRMING_MODE, retier=retier("files.remove_empty_folder", RiskTier.DESTRUCTIVE)
    )
    await gateway.execute(CREATE, principal="user:voice")

    with pytest.raises(ConfirmationRequiredError):
        await gateway.execute(UNDO, principal="user:voice")

    assert (tmp_path / "Orvane Test").is_dir()


async def test_a_refused_undo_stays_available_until_it_is_confirmed(
    ports: Phase1Ports, tmp_path: Path
) -> None:
    gateway = ports.gateway(
        mode=CONFIRMING_MODE, retier=retier("files.remove_empty_folder", RiskTier.DESTRUCTIVE)
    )
    await gateway.execute(CREATE, principal="user:local")
    with pytest.raises(ConfirmationRequiredError):
        await gateway.execute(UNDO, principal="user:local")

    await gateway.execute(ToolInvocation("__undo__", {}, confirmed=True), principal="user:local")

    assert not (tmp_path / "Orvane Test").exists()
    with pytest.raises(UndoError):
        await gateway.execute(UNDO, principal="user:local")


async def test_undo_with_nothing_to_undo_is_an_error(gateway: ActionGateway) -> None:
    with pytest.raises(UndoError):
        await gateway.execute(UNDO, principal="test")


# An action whose postcondition fails is never reported as done


async def test_an_unverified_action_is_rolled_back_and_reported(
    ports: Phase1Ports, tmp_path: Path
) -> None:
    # The volume is changed but reads back wrong: undo restores the previous level.
    ports.volume.level = 50
    gateway = ports.gateway()
    original_set = ports.volume.set_percent

    def set_then_drift(level: int) -> None:
        original_set(level)
        if level == 40:
            ports.volume.level = 41

    ports.volume.set_percent = set_then_drift  # a mixer that settles one step off

    with pytest.raises(ActionNotVerifiedError) as caught:
        await gateway.execute(ToolInvocation("system.set_volume", {"level": 40}), principal="t")

    assert caught.value.tool == "system.set_volume"
    assert caught.value.rollback is Rollback.ROLLED_BACK
    assert ports.volume.get_percent() == 50
    with pytest.raises(UndoError):
        await gateway.execute(UNDO, principal="t")


async def test_an_unverified_action_without_undo_cannot_be_rolled_back(
    ports: Phase1Ports,
) -> None:
    ports.apps.skip_effect = True

    with pytest.raises(ActionNotVerifiedError) as caught:
        await ports.gateway().execute(
            ToolInvocation("apps.open", {"app_id": "firefox-esr"}), principal="t"
        )

    assert caught.value.rollback is Rollback.NOT_POSSIBLE


async def test_a_rollback_that_needs_a_second_factor_waits_for_undo(
    ports: Phase1Ports, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text("x")
    ports.files.copy_instead = True  # the move happens, but not as the same file
    gateway = ports.gateway(mode=CONFIRMING_MODE, retier=retier("files.move", RiskTier.DESTRUCTIVE))

    with pytest.raises(ActionNotVerifiedError) as caught:
        await gateway.execute(
            ToolInvocation("files.move", MOVE.args, confirmed=True), principal="user:local"
        )

    assert caught.value.rollback is Rollback.AWAITING_UNDO
    assert (tmp_path / "b.txt").exists()
    with pytest.raises(ConfirmationRequiredError):
        await gateway.execute(UNDO, principal="user:local")
    with pytest.raises(ActionNotVerifiedError):  # undoing a copy is itself not the same file
        await gateway.execute(
            ToolInvocation("__undo__", {}, confirmed=True), principal="user:local"
        )
    assert (tmp_path / "a.txt").exists()


async def test_a_rollback_whose_own_check_fails_is_reported_as_failed(
    ports: Phase1Ports, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text("x")
    ports.files.copy_instead = True

    with pytest.raises(ActionNotVerifiedError) as caught:
        await ports.gateway().execute(MOVE, principal="t")

    assert caught.value.rollback is Rollback.FAILED
    assert (tmp_path / "a.txt").exists()
    assert not (tmp_path / "b.txt").exists()


async def test_a_rollback_that_cannot_run_keeps_the_action_undoable(
    ports: Phase1Ports, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text("x")
    ports.files.copy_instead = True
    gateway = ports.gateway()
    copy_move = ports.files.move
    calls = 0

    def copy_then_fail(source: Path, destination: Path) -> None:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise PermissionError("rollback blocked")
        copy_move(source, destination)

    ports.files.move = copy_then_fail  # the move copies; moving it back is refused

    with pytest.raises(ActionNotVerifiedError) as caught:
        await gateway.execute(MOVE, principal="t")

    assert caught.value.rollback is Rollback.FAILED
    assert (tmp_path / "b.txt").exists()
    ports.files.move = copy_move
    ports.files.copy_instead = False
    await gateway.execute(UNDO, principal="t")  # the user can still undo once the block clears
    assert (tmp_path / "a.txt").exists()


async def test_an_undo_that_cannot_be_confirmed_is_not_rolled_back_again(
    ports: Phase1Ports, tmp_path: Path
) -> None:
    gateway = ports.gateway()
    await gateway.execute(CREATE, principal="t")
    ports.folders.skip_effect = True

    with pytest.raises(ActionNotVerifiedError) as caught:
        await gateway.execute(UNDO, principal="t")

    assert caught.value.rollback is Rollback.NOT_POSSIBLE
    assert (tmp_path / "Orvane Test").is_dir()


async def test_a_rollback_the_mode_forbids_is_not_attempted(ports: Phase1Ports) -> None:
    # The create does nothing; its undo is tier 3, which the Phase 1 mode never allows.
    ports.folders.skip_effect = True
    gateway = ports.gateway(retier=retier("files.remove_empty_folder", RiskTier.DESTRUCTIVE))

    with pytest.raises(ActionNotVerifiedError) as caught:
        await gateway.execute(CREATE, principal="t")

    assert caught.value.rollback is Rollback.NOT_POSSIBLE
    assert ports.folders.created  # the create ran...
    with pytest.raises(UndoError):  # ...and nothing forbidden was left to undo
        await gateway.execute(UNDO, principal="t")
