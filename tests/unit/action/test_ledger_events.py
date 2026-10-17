"""`action.executed` and `action.unverified` registry and drafts."""

import pytest

from orvane.action.event_types import ACTION_EXECUTED_EVENT_TYPE, ACTION_UNVERIFIED_EVENT_TYPE
from orvane.action.ledger import (
    ACTION_EXECUTED_SPEC,
    ACTION_UNVERIFIED_SPEC,
    action_executed_draft,
    action_unverified_draft,
)
from orvane.action.manifest import ToolManifest
from orvane.action.registry import load_manifests
from orvane.action.spend import SpendDeclaration, SpendKind
from orvane.action.types import Rollback, RunRole, ToolInvocation, ToolOutcome, Unverified
from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import EventSchemaError
from orvane.kernel.events import EventId, NewEvent, SessionId
from orvane.kernel.registry import EventRegistry
from orvane.kernel.risk import Reversibility, RiskTier


def _manifest() -> ToolManifest:
    return ToolManifest(
        id="files.create_folder",
        description="create",
        risk=RiskTier.REVERSIBLE,
        reversibility=Reversibility.REVERSIBLE,
        postcondition="folder exists",
        spend=SpendDeclaration(kind=SpendKind.NONE),
        arguments={},
    )


def test_action_executed_validates_against_registry() -> None:
    registry = EventRegistry((ACTION_EXECUTED_SPEC,))
    outcome = ToolOutcome(
        manifest=_manifest(),
        args={"path": "demo"},
        result={"path": "/home/user/demo"},
        undo=ToolInvocation("files.remove_empty_folder", {"path": "demo"}),
    )
    draft = action_executed_draft(
        session=SessionId("ses_test"),
        outcome=outcome,
    )
    event = draft.attributed_to("user")
    registry.validate(event)


def test_action_executed_fixture_shape() -> None:
    registry = EventRegistry((ACTION_EXECUTED_SPEC,))
    case = {
        "session": "ses_1",
        "actor": "user",
        "data_class": DataClass.PERSONAL,
        "payload": {
            "tool": "files.create_folder",
            "args": {"path": "Orvane Test"},
            "result": {"path": "/home/user/Orvane Test"},
        },
        "meta": {"tool": "files.create_folder", "risk": 1, "reversibility": "R0"},
        "undo": {"tool": "files.remove_empty_folder", "args": {"path": "Orvane Test"}},
    }
    registry.validate(NewEvent.model_validate({**case, "type": ACTION_EXECUTED_EVENT_TYPE}))


@pytest.mark.parametrize("rollback", list(Rollback))
def test_action_unverified_validates_against_registry(rollback: Rollback) -> None:
    registry = EventRegistry((ACTION_UNVERIFIED_SPEC,))
    outcome = ToolOutcome(manifest=_manifest(), args={"path": "demo"}, result={}, undo=None)
    draft = action_unverified_draft(
        session=SessionId("ses_test"),
        report=Unverified(outcome, check="folder was not created"),
        rollback=rollback,
        compensating=False,
    )

    registry.validate(draft.attributed_to("user"))
    assert draft.meta == {
        "tool": "files.create_folder",
        "risk": 1,
        "reversibility": "R0",
        "compensating": False,
        "rollback": rollback.value,
    }


def test_action_unverified_metadata_holds_no_free_text() -> None:
    registry = EventRegistry((ACTION_UNVERIFIED_SPEC,))
    case = {
        "session": "ses_1",
        "actor": "user",
        "data_class": DataClass.PERSONAL,
        "type": ACTION_UNVERIFIED_EVENT_TYPE,
        "payload": {"tool": "files.create_folder", "check": "folder was not created"},
        "meta": {
            "tool": "files.create_folder",
            "risk": 1,
            "reversibility": "R0",
            "compensating": False,
            "rollback": "the user's note text",
        },
    }

    with pytest.raises(EventSchemaError, match=r"action\.unverified meta"):
        registry.validate(NewEvent.model_validate(case))


def test_events_written_before_the_outbox_still_validate() -> None:
    # Phase 1 and 3.1/3.2 Ledgers hold `action.executed` without `commits` or `commit`.
    registry = EventRegistry((ACTION_EXECUTED_SPEC,))
    legacy = {
        "session": "ses_1",
        "actor": "user",
        "data_class": DataClass.PERSONAL,
        "type": ACTION_EXECUTED_EVENT_TYPE,
        "payload": {"tool": "files.move", "args": {}, "result": {}},
        "meta": {"tool": "files.move", "risk": 2, "reversibility": "R0", "compensating": True},
    }

    registry.validate(NewEvent.model_validate(legacy))


def test_a_held_action_records_its_commit_and_a_commit_run_says_so() -> None:
    registry = EventRegistry((ACTION_EXECUTED_SPEC,))
    delete = {m.id: m for m in load_manifests()}["files.delete"]
    held = ToolOutcome(
        manifest=delete,
        args={"path": "a.txt"},
        result={},
        undo=ToolInvocation("files.release", {"held": "/h", "path": "/p"}),
        commit=ToolInvocation("files.purge", {"held": "/h"}),
    )

    draft = action_executed_draft(session=SessionId("ses_1"), outcome=held)
    commit = action_executed_draft(
        session=SessionId("ses_1"),
        outcome=held,
        role=RunRole.COMMIT,
        caused_by=EventId("evt_" + "1" * 32),
    )

    registry.validate(draft.attributed_to("user"))
    registry.validate(commit.attributed_to("user"))
    assert draft.payload["commit"] == {"tool": "files.purge", "args": {"held": "/h"}}
    assert commit.meta["commits"] is True
    assert commit.meta["compensating"] is False


def test_events_written_before_spending_was_recorded_still_validate() -> None:
    registry = EventRegistry((ACTION_EXECUTED_SPEC,))
    legacy = {
        "session": "ses_1",
        "actor": "user",
        "data_class": DataClass.PERSONAL,
        "type": ACTION_EXECUTED_EVENT_TYPE,
        "payload": {"tool": "files.move", "args": {}, "result": {}},
        "meta": {"tool": "files.move", "risk": 2, "reversibility": "R0", "commits": False},
    }

    registry.validate(NewEvent.model_validate(legacy))


@pytest.mark.parametrize("currency", ["usd", "US", "DOLLARS", "€€€"])
def test_spend_metadata_holds_only_a_currency_code(currency: str) -> None:
    registry = EventRegistry((ACTION_EXECUTED_SPEC,))
    case = {
        "session": "ses_1",
        "actor": "user",
        "data_class": DataClass.PERSONAL,
        "type": ACTION_EXECUTED_EVENT_TYPE,
        "payload": {"tool": "test.buy", "args": {}, "result": {}},
        "meta": {
            "tool": "test.buy",
            "risk": 2,
            "reversibility": "R3",
            "spent_minor": 100,
            "currency": currency,
        },
    }

    with pytest.raises(EventSchemaError):
        registry.validate(NewEvent.model_validate(case))
