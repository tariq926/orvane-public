"""Map reflex intents to tool invocations (still executed through the gateway)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Final, cast

from orvane.action.types import ToolInvocation
from orvane.reflex.catalog import (
    CloseApp,
    Intent,
    Mute,
    OpenApp,
    SetVolume,
    Undo,
    Unmute,
    VolumeDown,
    VolumeUp,
)

VOLUME_STEP: Final = 5
UNDO_TOOL_INVOCATION: Final = ToolInvocation("__undo__", {})


def invocation_for(intent: Intent) -> ToolInvocation | None:
    """Return the tool call for `intent`, or `None` if reflex should fall through."""
    if isinstance(intent, Undo):
        return UNDO_TOOL_INVOCATION
    builder = _INVOCATION_BUILDERS.get(type(intent))
    if builder is None:
        return None
    return builder(intent)


def _volume_level(intent: Intent) -> ToolInvocation:
    volume = cast(SetVolume, intent)
    return ToolInvocation("system.set_volume", {"level": volume.level.value})


def _open_app(intent: Intent) -> ToolInvocation:
    app_intent = cast(OpenApp, intent)
    return ToolInvocation("apps.open", {"app_id": app_intent.app.value})


def _close_app(intent: Intent) -> ToolInvocation:
    app_intent = cast(CloseApp, intent)
    return ToolInvocation("apps.close", {"app_id": app_intent.app.value})


def _volume_delta(delta: int) -> Callable[[Intent], ToolInvocation]:
    def _build(_intent: Intent) -> ToolInvocation:
        return ToolInvocation("system.set_volume", {"delta": delta})

    return _build


def _volume_muted(muted: bool) -> Callable[[Intent], ToolInvocation]:
    def _build(_intent: Intent) -> ToolInvocation:
        return ToolInvocation("system.set_volume", {"muted": muted})

    return _build


_INVOCATION_BUILDERS: dict[type[Intent], Callable[[Intent], ToolInvocation]] = {
    SetVolume: _volume_level,
    OpenApp: _open_app,
    CloseApp: _close_app,
    VolumeUp: _volume_delta(VOLUME_STEP),
    VolumeDown: _volume_delta(-VOLUME_STEP),
    Mute: _volume_muted(True),
    Unmute: _volume_muted(False),
}
