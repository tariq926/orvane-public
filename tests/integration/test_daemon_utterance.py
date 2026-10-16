"""The shared utterance path: reflex, planner, policy and gateway, typed or spoken."""

from __future__ import annotations

import asyncio

import pytest
from fakes.daemon import OpenDaemon
from fakes.scripted_backend import STOP, ScriptedBackend, scripted_model_client

from orvane.action.errors import (
    ActionNotVerifiedError,
    ExecutionError,
    NotUndoableError,
    UndoError,
)
from orvane.action.types import Rollback, ToolInvocation
from orvane.cognition.backend import StreamChunk
from orvane.cognition.messages import ToolCall
from orvane.glassbox.approvals import Approver, Factor
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.safety import StopSource
from orvane.kernel.risk import Reversibility, RiskTier
from orvane.voice.latency import Stage
from orvane.voice.macros import VoiceMacro
from orvane_daemon.utterance import (
    Acted,
    CannotUndo,
    Declined,
    Denied,
    Held,
    NeedsApproval,
    NoMatch,
    Replied,
    Stopped,
    Unconfirmed,
    UtteranceOutcome,
    acted,
    handle_utterance,
    outcome_body,
    refusal,
)

PRINCIPAL = "user:test"


class _Marks:
    """Records the stages an utterance marks."""

    def __init__(self) -> None:
        self.stages: list[Stage] = []

    def mark(self, stage: Stage) -> None:
        self.stages.append(stage)


def _create_folder(name: str) -> StreamChunk:
    return StreamChunk("", (ToolCall(name="files.create_folder", arguments={"path": name}),))


async def test_a_reflex_reply_is_routed_without_the_model(open_daemon: OpenDaemon) -> None:
    daemon = open_daemon(StreamChunk("the model must not be asked"))
    marks = _Marks()

    outcome = await handle_utterance(
        daemon.services, "what time is it", principal=PRINCIPAL, marker=marks
    )

    assert isinstance(outcome, Replied)
    assert outcome.text.startswith("It is ")
    assert marks.stages == [Stage.ROUTED]


async def test_a_model_action_is_executed_and_timed(open_daemon: OpenDaemon) -> None:
    daemon = open_daemon(_create_folder("Plans"))
    marks = _Marks()

    outcome = await handle_utterance(
        daemon.services, "make a folder called Plans", principal=PRINCIPAL, marker=marks
    )

    assert isinstance(outcome, Acted)
    assert outcome.tool == "files.create_folder"
    assert (daemon.home / "Plans").is_dir()
    assert marks.stages == [Stage.ROUTED, Stage.FIRST_MODEL_TEXT]


async def test_a_reflex_tool_runs_through_the_gateway(open_daemon: OpenDaemon) -> None:
    daemon = open_daemon(_create_folder("Plans"))
    await handle_utterance(daemon.services, "make a folder called Plans", principal=PRINCIPAL)

    outcome = await handle_utterance(daemon.services, "undo", principal=PRINCIPAL)

    assert isinstance(outcome, Acted)
    assert not (daemon.home / "Plans").exists()


async def test_undo_with_nothing_done_says_there_is_nothing_to_undo(
    open_daemon: OpenDaemon,
) -> None:
    daemon = open_daemon()

    outcome = await handle_utterance(daemon.services, "undo", principal=PRINCIPAL)

    assert outcome == CannotUndo(tool=None, reversibility=None)


async def test_a_tool_above_the_mode_is_denied_without_asking_for_confirmation(
    open_daemon: OpenDaemon,
) -> None:
    move = ToolCall(name="files.move", arguments={"source": "a.txt", "destination": "b.txt"})
    daemon = open_daemon(StreamChunk("", (move,)))
    daemon.services.gateway.mode = ModeDefinition(
        allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE)
    )
    (daemon.home / "a.txt").write_text("a", encoding="utf-8")

    outcome = await handle_utterance(daemon.services, "move a to b", principal=PRINCIPAL)

    assert outcome == Denied("PolicyDeniedError", needs_confirmation=False)
    assert (daemon.home / "a.txt").is_file()


async def test_a_tool_needing_confirmation_says_so(open_daemon: OpenDaemon) -> None:
    move = ToolCall(name="files.move", arguments={"source": "a.txt", "destination": "b.txt"})
    daemon = open_daemon(StreamChunk("", (move,)))
    daemon.services.gateway.mode = daemon.services.modes.get("dev")
    (daemon.home / "a.txt").write_text("a", encoding="utf-8")

    outcome = await handle_utterance(daemon.services, "move a to b", principal=PRINCIPAL)

    assert isinstance(outcome, NeedsApproval)
    assert outcome.card.tool == "files.move"
    assert outcome.card.summary == "Move ~/a.txt to ~/b.txt"
    assert (daemon.home / "a.txt").is_file()


async def test_without_a_model_an_unknown_utterance_is_no_match(open_daemon: OpenDaemon) -> None:
    daemon = open_daemon()
    daemon.services.model_client = None

    outcome = await handle_utterance(daemon.services, "write me a poem", principal=PRINCIPAL)

    assert isinstance(outcome, NoMatch)


async def test_a_model_with_nothing_to_say_is_no_match(open_daemon: OpenDaemon) -> None:
    daemon = open_daemon(StreamChunk("   "))

    outcome = await handle_utterance(daemon.services, "write me a poem", principal=PRINCIPAL)

    assert isinstance(outcome, NoMatch)


@pytest.mark.parametrize(
    ("outcome", "body"),
    [
        (Replied("hi"), {"kind": "reply", "text": "hi"}),
        (
            Acted(tool="files.create_folder", result={"path": "x"}),
            {"kind": "action", "tool": "files.create_folder", "result": {"path": "x"}},
        ),
        (NoMatch("no_intent"), {"kind": "no_match", "reason": "no_intent"}),
        (
            Denied("ConfirmationRequiredError", needs_confirmation=True),
            {"kind": "denied", "reason": "ConfirmationRequiredError"},
        ),
        (
            Unconfirmed(tool="files.move", rollback=Rollback.ROLLED_BACK),
            {"kind": "unconfirmed", "tool": "files.move", "rollback": "rolled_back"},
        ),
        (
            CannotUndo(tool="apps.open", reversibility=Reversibility.REVERSIBLE),
            {"kind": "cannot_undo", "tool": "apps.open", "reversibility": "R0"},
        ),
    ],
)
def test_outcomes_keep_the_http_response_shape(
    outcome: UtteranceOutcome, body: dict[str, object]
) -> None:
    assert outcome_body(outcome) == body


def test_an_unconfirmed_action_is_reported_as_unconfirmed_not_denied() -> None:
    err = ActionNotVerifiedError("apps.open", Rollback.NOT_POSSIBLE)

    assert refusal(err) == Unconfirmed(tool="apps.open", rollback=Rollback.NOT_POSSIBLE)


def test_other_failures_are_denied_by_error_type_only() -> None:
    assert refusal(ExecutionError("/home/u/secret path")) == Denied("ExecutionError")


def test_an_action_without_undo_is_reported_as_not_undoable() -> None:
    err = NotUndoableError("system.type_text", Reversibility.IRREVERSIBLE)

    assert refusal(err) == CannotUndo("system.type_text", Reversibility.IRREVERSIBLE)


def test_a_malformed_undo_is_denied_by_error_type() -> None:
    assert refusal(UndoError("bad")) == Denied("UndoError")


async def test_a_model_asking_to_delete_by_voice_never_deletes(open_daemon: OpenDaemon) -> None:
    delete = ToolCall(name="files.delete", arguments={"path": "thesis.pdf"})
    daemon = open_daemon(StreamChunk("", (delete,)))
    daemon.services.gateway.mode = ModeDefinition(
        allow_tiers=(
            RiskTier.OBSERVE,
            RiskTier.REVERSIBLE,
            RiskTier.IMPACTFUL,
            RiskTier.DESTRUCTIVE,
        ),
        confirm_tiers=(RiskTier.DESTRUCTIVE,),
    )
    (daemon.home / "thesis.pdf").write_bytes(b"years of work")

    outcome = await handle_utterance(daemon.services, "delete my thesis", principal="user:voice")

    assert isinstance(outcome, NeedsApproval)
    assert outcome.card.factor is Factor.CODE
    assert (daemon.home / "thesis.pdf").read_bytes() == b"years of work"


async def test_a_held_action_is_reported_with_its_countdown(open_daemon: OpenDaemon) -> None:
    daemon = open_daemon()
    gateway = daemon.services.gateway
    gateway.mode = ModeDefinition(
        allow_tiers=(
            RiskTier.OBSERVE,
            RiskTier.REVERSIBLE,
            RiskTier.IMPACTFUL,
            RiskTier.DESTRUCTIVE,
        ),
    )
    (daemon.home / "old.txt").write_text("x")
    outcome = await gateway.execute(
        ToolInvocation("files.delete", {"path": "old.txt"}), principal=PRINCIPAL
    )

    reported = acted(outcome, hold_s=gateway.hold_s)

    assert reported == Held(tool="files.delete", seconds=10)
    assert outcome_body(reported) == {"kind": "held", "tool": "files.delete", "seconds": 10}
    await gateway.cancel_held()


# The kill switch: no model involved, and nothing asked for before a stop runs after it

UP_TO_TIER_3 = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE)
)


@pytest.mark.parametrize("phrase", ["stop", "cancel"])
async def test_saying_stop_empties_the_outbox_without_the_model(
    open_daemon: OpenDaemon, phrase: str
) -> None:
    daemon = open_daemon(StreamChunk("the model must not be asked"))
    daemon.services.gateway.mode = UP_TO_TIER_3
    (daemon.home / "old.txt").write_text("keep")
    await daemon.services.gateway.execute(
        ToolInvocation("files.delete", {"path": "old.txt"}), principal=PRINCIPAL
    )

    outcome = await handle_utterance(daemon.services, phrase, principal="user:voice")

    assert outcome == Stopped(cancelled=1, safe_mode=False)
    assert (daemon.home / "old.txt").read_text() == "keep"


async def test_after_the_panic_phrase_requests_are_refused_until_resumed(
    open_daemon: OpenDaemon,
) -> None:
    daemon = open_daemon(_create_folder("Plans"))

    panic = await handle_utterance(daemon.services, "emergency stop", principal="user:voice")
    refused = await handle_utterance(
        daemon.services, "make a folder called Plans", principal=PRINCIPAL
    )

    assert panic == Stopped(cancelled=0, safe_mode=True)
    assert refused == Denied("SafeModeError")
    assert not (daemon.home / "Plans").exists()


async def test_a_tool_call_that_arrives_after_a_stop_is_refused(open_daemon: OpenDaemon) -> None:
    gate = asyncio.Event()
    asked = asyncio.Event()

    class _Thinking(ScriptedBackend):
        async def stream(self, body):
            asked.set()
            await gate.wait()  # the model is still thinking when "stop" is said
            async for chunk in super().stream(body):
                yield chunk

    daemon = open_daemon()
    daemon.services.model_client = scripted_model_client(_Thinking(_create_folder("Plans"), STOP))
    request = asyncio.ensure_future(
        handle_utterance(daemon.services, "make a folder called Plans", principal=PRINCIPAL)
    )
    await asked.wait()

    await daemon.services.kill_switch.stop(StopSource.TYPED)
    gate.set()

    assert await request == Denied("StoppedError")
    assert not (daemon.home / "Plans").exists()


# Approvals: voice can ask and decline, but only typing approves

DEV_LIKE = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
    confirm_tiers=(RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
)


async def test_a_spoken_move_is_previewed_and_runs_only_when_approved_by_typing(
    open_daemon: OpenDaemon,
) -> None:
    move = ToolCall(name="files.move", arguments={"source": "a.txt", "destination": "b.txt"})
    daemon = open_daemon(StreamChunk("", (move,)))
    daemon.services.gateway.mode = DEV_LIKE
    (daemon.home / "a.txt").write_text("a")

    asked = await handle_utterance(daemon.services, "move a to b", principal="user:voice")
    assert isinstance(asked, NeedsApproval)
    assert asked.card.summary == "Move ~/a.txt to ~/b.txt"
    assert (daemon.home / "a.txt").exists()

    spoken_yes = await handle_utterance(daemon.services, "yes", principal="user:voice")
    assert spoken_yes == Denied("TypedApprovalRequiredError")
    assert (daemon.home / "a.txt").exists()

    await daemon.services.gateway.approve(
        asked.card.approval, approver=Approver.TYPED, principal="user:local"
    )

    assert (daemon.home / "b.txt").read_text() == "a"


async def test_a_spoken_yes_never_grants_a_destructive_action(open_daemon: OpenDaemon) -> None:
    delete = ToolCall(name="files.delete", arguments={"path": "thesis.pdf"})
    daemon = open_daemon(StreamChunk("", (delete,)))
    daemon.services.gateway.mode = DEV_LIKE
    (daemon.home / "thesis.pdf").write_bytes(b"work")

    asked = await handle_utterance(daemon.services, "delete my thesis", principal="user:voice")
    refused = await handle_utterance(daemon.services, "yes", principal="user:voice")

    assert isinstance(asked, NeedsApproval)
    assert refused == Denied("TypedApprovalRequiredError")
    assert (daemon.home / "thesis.pdf").read_bytes() == b"work"


async def test_no_declines_and_yes_with_nothing_waiting_says_so(open_daemon: OpenDaemon) -> None:
    move = ToolCall(name="files.move", arguments={"source": "a.txt", "destination": "b.txt"})
    daemon = open_daemon(StreamChunk("", (move,)))
    daemon.services.gateway.mode = DEV_LIKE
    (daemon.home / "a.txt").write_text("a")
    await handle_utterance(daemon.services, "move a to b", principal="user:voice")

    declined = await handle_utterance(daemon.services, "no", principal="user:voice")
    nothing = await handle_utterance(daemon.services, "yes", principal="user:voice")

    assert declined == Declined()
    assert nothing == Denied("NoSuchApprovalError")
    assert (daemon.home / "a.txt").exists()


# Explain-Why: every action can say what was asked and how it was decided


async def test_why_explains_the_last_action_from_its_spoken_request(
    open_daemon: OpenDaemon,
) -> None:
    daemon = open_daemon(_create_folder("Plans"))
    await handle_utterance(daemon.services, "make a folder called Plans", principal="user:voice")

    why = await handle_utterance(daemon.services, "why did you do that", principal="user:voice")

    assert isinstance(why, Replied)
    assert why.text.startswith('You asked "make a folder called Plans" by voice at ')
    assert "The planner model chose this action." in why.text
    assert "It did this: Create the folder ~/Plans." in why.text


async def test_why_with_nothing_done_says_so(open_daemon: OpenDaemon) -> None:
    daemon = open_daemon()

    why = await handle_utterance(daemon.services, "why", principal="user:voice")

    assert why == Replied("I haven't done anything to explain yet.")


async def test_a_macro_step_is_explained_by_the_macro_request(open_daemon: OpenDaemon) -> None:
    daemon = open_daemon(_create_folder("Plans"))
    daemon.services.macros = (
        VoiceMacro(id="plan_day", trigger="plan my day", steps=("make a folder called Plans",)),
    )

    await handle_utterance(daemon.services, "plan my day", principal="user:voice")
    why = await daemon.services.gateway.explain(None)

    assert why.startswith('You asked "plan my day" by voice at ')
    assert "It was a step of one of your voice macros." in why
