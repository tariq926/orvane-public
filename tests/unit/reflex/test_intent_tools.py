"""Reflex intents map to gateway tool invocations."""

from orvane.action.types import ToolInvocation
from orvane.reflex.catalog import AppId, OpenApp, Percent, SetVolume, Undo, VolumeUp
from orvane.reflex.intent_tools import UNDO_TOOL_INVOCATION, invocation_for


def test_set_volume_maps_to_system_tool() -> None:
    intent = SetVolume(level=Percent(40))
    assert invocation_for(intent) == ToolInvocation("system.set_volume", {"level": 40})


def test_open_app_maps_to_apps_tool() -> None:
    intent = OpenApp(app=AppId("firefox"))
    assert invocation_for(intent) == ToolInvocation("apps.open", {"app_id": "firefox"})


def test_undo_maps_to_internal_undo() -> None:
    assert invocation_for(Undo()) == UNDO_TOOL_INVOCATION


def test_volume_up_maps_to_delta() -> None:
    from orvane.reflex.intent_tools import VOLUME_STEP

    assert invocation_for(VolumeUp()) == ToolInvocation("system.set_volume", {"delta": VOLUME_STEP})
