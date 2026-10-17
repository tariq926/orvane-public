"""The Reliability Ladder, first slice (U4): a tool may have a second way to do the same thing.

Verified execution (U5) retries once on the next method: straight away when a method could not
act at all (its command is missing or failed, so nothing happened), and after a confirmed
rollback when it acted but its effect could not be confirmed. Each method brings its own
postcondition, so its effect is read back the same way it was made.

Today the methods are both native command-line tools (rung 1): `pactl` then `wpctl` for volume,
and `gtk-launch` then `gio launch` for apps. The accessibility, OCR and vision rungs come with
perception in later phases.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from orvane.action.ports import AppLauncher, VolumeControl
    from orvane.action.postconditions import Postcondition
    from orvane.action.registry import ToolHandler

MAX_ATTEMPTS: Final = 2
"""The first method, then one retry on the next (blueprint U5)."""


@dataclass(frozen=True, slots=True)
class ToolMethod:
    """One more way to carry out a tool: its handler and the check that reads its effect back.

    Attributes:
        name: Recorded on the action when it ran (for example `wpctl`); the first method has
            no name.
        handler: Runs the tool this way.
        postcondition: Confirms the effect through the same port.
    """

    name: str
    handler: ToolHandler
    postcondition: Postcondition


@dataclass(frozen=True, slots=True)
class Fallbacks:
    """Second methods for the tools that have one, each named and bound to its own port."""

    volume: tuple[str, VolumeControl] | None = None
    apps: tuple[str, AppLauncher] | None = None
