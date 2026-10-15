"""`action.executed` registry and drafts."""

from orvane.action.event_types import ACTION_EXECUTED_EVENT_TYPE
from orvane.action.ledger import ACTION_EXECUTED_SPEC, action_executed_draft
from orvane.action.manifest import ToolManifest
from orvane.action.types import ToolInvocation, ToolOutcome
from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import NewEvent, SessionId
from orvane.kernel.registry import EventRegistry
from orvane.kernel.risk import Reversibility, RiskTier


def _manifest() -> ToolManifest:
    return ToolManifest(
        id="files.create_folder",
        description="create",
        risk=RiskTier.REVERSIBLE,
        reversibility=Reversibility.REVERSIBLE,
        postcondition="folder exists",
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
        undo=outcome.undo,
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
