"""The Phase 1 tools behind the gateway: verified execution, rollback and undo."""

from pathlib import Path

import pytest
from assertions import assert_unchained
from fakes.actions import FakeSystemPassword, Phase1Ports, retier

from orvane.action.errors import (
    ActionNotVerifiedError,
    CannotHoldError,
    NothingToUndoError,
    NotUndoableError,
    ProtectedPathError,
    UndoError,
)
from orvane.action.types import Args, Rollback, ToolInvocation
from orvane.glassbox.approvals import Approver, Factor
from orvane.glassbox.errors import (
    ConfirmationRequiredError,
    NoSuchApprovalError,
    PolicyDeniedError,
    SecondFactorRequiredError,
    SystemAuthenticationFailedError,
    TypedApprovalRequiredError,
)
from orvane.glassbox.gateway import ActionGateway
from orvane.glassbox.modes import ModeDefinition
from orvane.kernel.events import SessionId
from orvane.kernel.ledger import Ledger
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
async def gateway(ports: Phase1Ports, action_ledger: Ledger) -> ActionGateway:
    return ports.gateway(action_ledger)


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
    action_ledger: Ledger, ports: Phase1Ports, tmp_path: Path
) -> None:
    gateway = ports.gateway(
        action_ledger,
        mode=CONFIRMING_MODE,
        retier=retier("files.remove_empty_folder", RiskTier.IMPACTFUL),
    )
    await gateway.execute(CREATE, principal="user:voice")

    await gateway.execute(UNDO, principal="user:voice")

    assert not (tmp_path / "Orvane Test").exists()


async def test_an_unconfirmed_undo_never_runs_a_tier_3_compensation(
    action_ledger: Ledger, ports: Phase1Ports, tmp_path: Path
) -> None:
    gateway = ports.gateway(
        action_ledger,
        mode=CONFIRMING_MODE,
        retier=retier("files.remove_empty_folder", RiskTier.DESTRUCTIVE),
    )
    await gateway.execute(CREATE, principal="user:voice")

    with pytest.raises(ConfirmationRequiredError):
        await gateway.execute(UNDO, principal="user:voice")

    assert (tmp_path / "Orvane Test").is_dir()


async def test_a_refused_undo_stays_available_until_it_is_confirmed(
    action_ledger: Ledger, ports: Phase1Ports, tmp_path: Path
) -> None:
    gateway = ports.gateway(
        action_ledger,
        mode=CONFIRMING_MODE,
        retier=retier("files.remove_empty_folder", RiskTier.DESTRUCTIVE),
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
    action_ledger: Ledger, ports: Phase1Ports, tmp_path: Path
) -> None:
    # The volume is changed but reads back wrong: undo restores the previous level.
    ports.volume.level = 50
    gateway = ports.gateway(action_ledger)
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
    action_ledger: Ledger,
    ports: Phase1Ports,
) -> None:
    ports.apps.skip_effect = True

    with pytest.raises(ActionNotVerifiedError) as caught:
        await ports.gateway(action_ledger).execute(
            ToolInvocation("apps.open", {"app_id": "firefox-esr"}), principal="t"
        )

    assert caught.value.rollback is Rollback.NOT_POSSIBLE


async def test_a_rollback_that_needs_a_second_factor_waits_for_undo(
    action_ledger: Ledger, ports: Phase1Ports, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text("x")
    ports.files.copy_instead = True  # the move happens, but not as the same file
    gateway = ports.gateway(
        action_ledger, mode=CONFIRMING_MODE, retier=retier("files.move", RiskTier.DESTRUCTIVE)
    )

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
    action_ledger: Ledger, ports: Phase1Ports, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text("x")
    ports.files.copy_instead = True

    with pytest.raises(ActionNotVerifiedError) as caught:
        await ports.gateway(action_ledger).execute(MOVE, principal="t")

    assert caught.value.rollback is Rollback.FAILED
    assert (tmp_path / "a.txt").exists()
    assert not (tmp_path / "b.txt").exists()


async def test_a_rollback_that_cannot_run_keeps_the_action_undoable(
    action_ledger: Ledger, ports: Phase1Ports, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text("x")
    ports.files.copy_instead = True
    gateway = ports.gateway(action_ledger)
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
    action_ledger: Ledger, ports: Phase1Ports, tmp_path: Path
) -> None:
    gateway = ports.gateway(action_ledger)
    await gateway.execute(CREATE, principal="t")
    ports.folders.skip_effect = True

    with pytest.raises(ActionNotVerifiedError) as caught:
        await gateway.execute(UNDO, principal="t")

    assert caught.value.rollback is Rollback.NOT_POSSIBLE
    assert (tmp_path / "Orvane Test").is_dir()


async def test_a_rollback_the_mode_forbids_is_not_attempted(
    action_ledger: Ledger, ports: Phase1Ports
) -> None:
    # The create does nothing; its undo is tier 3, which the Phase 1 mode never allows.
    ports.folders.skip_effect = True
    gateway = ports.gateway(
        action_ledger, retier=retier("files.remove_empty_folder", RiskTier.DESTRUCTIVE)
    )

    with pytest.raises(ActionNotVerifiedError) as caught:
        await gateway.execute(CREATE, principal="t")

    assert caught.value.rollback is Rollback.NOT_POSSIBLE
    assert ports.folders.created  # the create ran, and its forbidden undo was never attempted
    with pytest.raises(PolicyDeniedError):  # asking again is refused the same way
        await gateway.execute(UNDO, principal="t")


# The undo stack comes from the Ledger: it survives restarts and sessions


VOLUME_40 = ToolInvocation("system.set_volume", {"level": 40})
OPEN_FIREFOX = ToolInvocation("apps.open", {"app_id": "firefox-esr"})


async def test_undo_survives_a_restart_and_a_new_session(
    ports: Phase1Ports, action_ledger: Ledger, tmp_path: Path
) -> None:
    await ports.gateway(action_ledger, session=SessionId("ses_before")).execute(
        CREATE, principal="t"
    )

    restarted = ports.gateway(action_ledger, session=SessionId("ses_after"))
    await restarted.execute(UNDO, principal="t")

    assert not (tmp_path / "Orvane Test").exists()


async def test_an_older_action_can_be_undone_by_its_id(
    ports: Phase1Ports, gateway: ActionGateway, tmp_path: Path
) -> None:
    await gateway.execute(CREATE, principal="t")
    await gateway.execute(VOLUME_40, principal="t")
    older = (await gateway.history.current()).entries()[-1]
    assert older.tool == "files.create_folder"

    await gateway.execute(ToolInvocation("__undo__", {"action": older.action}), principal="t")

    assert not (tmp_path / "Orvane Test").exists()
    assert ports.volume.get_percent() == 40  # the newer action is untouched
    assert [e.tool for e in (await gateway.history.current()).entries()] == ["system.set_volume"]


@pytest.mark.parametrize("args", [{"action": "evt_missing"}, {"action": 7}, {"other": "x"}])
async def test_an_unknown_or_malformed_action_id_undoes_nothing(
    gateway: ActionGateway, args: Args
) -> None:
    await gateway.execute(CREATE, principal="t")

    with pytest.raises(UndoError):
        await gateway.execute(ToolInvocation("__undo__", args), principal="t")

    assert len((await gateway.history.current()).entries()) == 1


async def test_undo_never_reaches_past_an_opened_app(
    ports: Phase1Ports, gateway: ActionGateway
) -> None:
    await gateway.execute(VOLUME_40, principal="t")
    await gateway.execute(OPEN_FIREFOX, principal="t")

    with pytest.raises(NotUndoableError) as caught:
        await gateway.execute(UNDO, principal="t")

    assert caught.value.tool == "apps.open"
    assert ports.volume.get_percent() == 40
    assert "firefox-esr" in ports.processes.running_programs


async def test_typed_text_is_reported_as_impossible_to_undo(gateway: ActionGateway) -> None:
    await gateway.execute(
        ToolInvocation("system.type_text", {"text": "hello"}, confirmed=True), principal="t"
    )

    with pytest.raises(NotUndoableError) as caught:
        await gateway.execute(UNDO, principal="t")

    assert caught.value.reversibility is Reversibility.IRREVERSIBLE


async def test_with_nothing_done_there_is_nothing_to_undo(gateway: ActionGateway) -> None:
    with pytest.raises(NothingToUndoError):
        await gateway.execute(UNDO, principal="t")


async def test_undoing_a_note_moves_it_to_the_trash(
    ports: Phase1Ports, gateway: ActionGateway, tmp_path: Path
) -> None:
    await gateway.execute(
        ToolInvocation("notes.create", {"title": "Groceries", "body": "milk"}), principal="t"
    )

    await gateway.execute(UNDO, principal="t")

    assert not (tmp_path / "Notes" / "Groceries.md").exists()
    assert (tmp_path / "Trash" / "Groceries.md").read_text().endswith("milk\n")


async def test_unmuting_an_unmuted_output_is_undone_as_a_no_op(
    ports: Phase1Ports, gateway: ActionGateway
) -> None:
    await gateway.execute(ToolInvocation("system.set_volume", {"muted": False}), principal="t")

    await gateway.execute(UNDO, principal="t")

    assert not ports.volume.is_muted()
    with pytest.raises(NothingToUndoError):
        await gateway.execute(UNDO, principal="t")


# Approvals: the preview card, then exactly the previewed action, by the right factor


async def test_an_impactful_action_asks_then_runs_exactly_as_previewed(
    ports: Phase1Ports, action_ledger: Ledger, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text("x")
    gateway = ports.gateway(action_ledger, mode=CONFIRMING_MODE)

    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(MOVE, principal="user:voice")
    card = caught.value.card
    assert card is not None
    assert card.summary == "Move ~/a.txt to ~/b.txt"
    assert (tmp_path / "a.txt").exists()

    await gateway.approve(card.approval, approver=Approver.TYPED, principal="user:local")

    assert (tmp_path / "b.txt").exists()
    types = [e.record.event.type for e in action_ledger.iter_events()]
    assert types[:2] == ["approval.requested", "approval.decided"]


async def test_a_destructive_action_runs_only_with_the_code(
    ports: Phase1Ports, action_ledger: Ledger, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text("x")
    gateway = ports.gateway(action_ledger, mode=CONFIRMING_MODE)

    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(ToolInvocation("files.delete", {"path": "a.txt"}), principal="u")
    card = caught.value.card
    assert card is not None and card.consequence.startswith("It waits")
    with pytest.raises(SecondFactorRequiredError):
        await gateway.approve(card.approval, approver=Approver.TYPED, principal="u")

    await gateway.approve(
        card.approval, approver=Approver.TYPED, principal="u", code=ports.screen.codes[-1]
    )

    assert not (tmp_path / "a.txt").exists()
    await gateway.cancel_held()


async def test_a_grant_after_the_mode_changed_is_refused(
    ports: Phase1Ports, action_ledger: Ledger, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text("x")
    gateway = ports.gateway(action_ledger, mode=CONFIRMING_MODE)
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(MOVE, principal="u")
    gateway.mode = ModeDefinition(allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE))

    with pytest.raises(PolicyDeniedError):
        await gateway.approve(caught.value.card.approval, approver=Approver.TYPED, principal="u")

    assert (tmp_path / "a.txt").exists()


async def test_a_declined_approval_never_runs(
    ports: Phase1Ports, action_ledger: Ledger, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text("x")
    gateway = ports.gateway(action_ledger, mode=CONFIRMING_MODE)
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(MOVE, principal="u")
    approval = caught.value.card.approval

    await gateway.decline(approval)

    with pytest.raises(NoSuchApprovalError):
        await gateway.approve(approval, approver=Approver.TYPED, principal="u")
    assert (tmp_path / "a.txt").exists()
    outcomes = [e.record.event.meta.get("outcome") for e in action_ledger.iter_events()]
    assert "declined" in outcomes


async def test_a_tier_3_undo_goes_through_an_approval(
    ports: Phase1Ports, action_ledger: Ledger, tmp_path: Path
) -> None:
    gateway = ports.gateway(
        action_ledger,
        mode=CONFIRMING_MODE,
        retier=retier("files.remove_empty_folder", RiskTier.DESTRUCTIVE),
    )
    await gateway.execute(CREATE, principal="u")
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(UNDO, principal="u")

    await gateway.approve(
        caught.value.card.approval,
        approver=Approver.TYPED,
        principal="u",
        code=ports.screen.codes[-1],
    )

    assert not (tmp_path / "Orvane Test").exists()


class _RecordingTyper:
    def __init__(self) -> None:
        self.typed: list[str] = []

    async def type_text(self, text: str) -> None:
        self.typed.append(text)


async def test_an_irreversible_action_asks_for_the_code_even_where_its_tier_would_not(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    typer = _RecordingTyper()
    ports = Phase1Ports(home=tmp_path, typer=typer)
    unconfirmed = ModeDefinition(
        allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL)
    )
    gateway = ports.gateway(action_ledger, mode=unconfirmed)
    typing = ToolInvocation("system.type_text", {"text": "hello"})

    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(typing, principal="u")
    card = caught.value.card
    assert card is not None and card.consequence == "This cannot be undone."
    assert typer.typed == []
    with pytest.raises(SecondFactorRequiredError):
        await gateway.approve(card.approval, approver=Approver.TYPED, principal="u")
    assert typer.typed == []

    await gateway.approve(
        card.approval, approver=Approver.TYPED, principal="u", code=ports.screen.codes[-1]
    )

    assert typer.typed == ["hello"]


# The system password (polkit) as the second factor


async def test_the_system_password_approves_a_destructive_action(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    (tmp_path / "a.txt").write_text("x")
    password = FakeSystemPassword(answers=[True])
    ports = Phase1Ports(home=tmp_path)
    gateway = ports.gateway(action_ledger, mode=CONFIRMING_MODE, system_password=password)

    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(ToolInvocation("files.delete", {"path": "a.txt"}), principal="u")
    card = caught.value.card
    assert card is not None and card.factor is Factor.SYSTEM
    assert ports.screen.codes == []

    await gateway.approve(card.approval, approver=Approver.TYPED, principal="u")

    assert password.asked == [card]
    assert not (tmp_path / "a.txt").exists()
    await gateway.cancel_held()


async def test_a_refused_system_password_runs_nothing_and_closes_after_three(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    (tmp_path / "a.txt").write_text("x")
    password = FakeSystemPassword(answers=[False, False, False])
    gateway = Phase1Ports(home=tmp_path).gateway(
        action_ledger, mode=CONFIRMING_MODE, system_password=password
    )
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(ToolInvocation("files.delete", {"path": "a.txt"}), principal="u")
    card = caught.value.card
    assert card is not None

    left = []
    for _ in range(3):
        with pytest.raises(SystemAuthenticationFailedError) as failed:
            await gateway.approve(card.approval, approver=Approver.TYPED, principal="u")
        left.append(failed.value.attempts_left)

    assert left == [2, 1, 0]
    assert (tmp_path / "a.txt").exists()
    with pytest.raises(NoSuchApprovalError):
        await gateway.approve(card.approval, approver=Approver.TYPED, principal="u")
    decided = [
        e.record.event.meta.get("outcome")
        for e in action_ledger.iter_events()
        if e.record.event.type == "approval.decided"
    ]
    assert decided == ["not_authenticated"]


async def test_a_spoken_yes_never_opens_the_system_password_dialog(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    password = FakeSystemPassword()
    gateway = Phase1Ports(home=tmp_path).gateway(
        action_ledger, mode=CONFIRMING_MODE, system_password=password
    )
    (tmp_path / "a.txt").write_text("x")
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(ToolInvocation("files.delete", {"path": "a.txt"}), principal="u")
    card = caught.value.card
    assert card is not None

    with pytest.raises(TypedApprovalRequiredError):
        await gateway.approve(card.approval, approver=Approver.VOICE, principal="u")

    assert password.asked == []
    assert (tmp_path / "a.txt").exists()


async def test_a_system_password_card_without_polkit_is_never_granted(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    gateway = Phase1Ports(home=tmp_path).gateway(
        action_ledger, mode=CONFIRMING_MODE, system_password=FakeSystemPassword()
    )
    gateway.system_auth = None
    (tmp_path / "a.txt").write_text("x")
    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(ToolInvocation("files.delete", {"path": "a.txt"}), principal="u")
    card = caught.value.card
    assert card is not None

    with pytest.raises(SecondFactorRequiredError):
        await gateway.approve(card.approval, approver=Approver.TYPED, principal="u")

    assert (tmp_path / "a.txt").exists()


@pytest.mark.parametrize(
    ("refusal", "error"),
    [
        (PermissionError("protected"), ProtectedPathError),
        (OSError(18, "Invalid cross-device link"), CannotHoldError),
        (OSError(30, "Read-only file system"), CannotHoldError),
    ],
)
async def test_a_delete_that_cannot_be_held_says_why(
    tmp_path: Path, refusal: OSError, error: type[Exception]
) -> None:
    ports = Phase1Ports(home=tmp_path)
    (tmp_path / "a.txt").write_text("x")
    ports.holding.refuse = refusal
    delete = ports.registry().handler("files.delete")

    with pytest.raises(error) as caught:
        await delete({"path": "a.txt"})

    assert_unchained(caught.value)
    assert (tmp_path / "a.txt").read_text() == "x"
