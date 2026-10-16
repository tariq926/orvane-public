"""Plain-language reports of actions that could not be confirmed or undone (U5, U19).

Voice and the CLI say the same words, so what the user is told never depends on how they asked.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from orvane.action.types import Rollback
from orvane.kernel.risk import Reversibility

UNCONFIRMED_MESSAGES: Final[Mapping[Rollback, str]] = MappingProxyType(
    {
        Rollback.ROLLED_BACK: "I couldn't confirm that worked, so I undid it.",
        Rollback.AWAITING_UNDO: "I couldn't confirm that worked. Say undo that to reverse it.",
        Rollback.FAILED: "I couldn't confirm that worked, and undoing it failed too.",
        Rollback.NOT_POSSIBLE: "I couldn't confirm that worked.",
    }
)


def unconfirmed_message(rollback: Rollback) -> str:
    """Return what to tell the user about an unconfirmed action and its rollback."""
    return UNCONFIRMED_MESSAGES[rollback]


NOTHING_TO_UNDO: Final = "There's nothing to undo."
CANNOT_EVER_UNDO: Final = "That can't be undone."
CANNOT_CLOSE_APPS: Final = "I can't close apps yet."
CANNOT_UNDO_YET: Final = "I can't undo that yet."


def cannot_undo_message(tool: str | None, reversibility: Reversibility | None) -> str:
    """Return why nothing was undone: nothing left, or the latest action has no undo.

    Args:
        tool: The action that could not be undone; None when there was nothing to undo.
        reversibility: Its declared class; an R3 action is said to be impossible to undo,
            anything else not undoable *yet*.
    """
    if tool is None:
        return NOTHING_TO_UNDO
    if reversibility is Reversibility.IRREVERSIBLE:
        return CANNOT_EVER_UNDO
    if tool == "apps.open":
        return CANNOT_CLOSE_APPS
    return CANNOT_UNDO_YET


def held_message(seconds: int) -> str:
    """Return what to say when a delayable action waits in the Outbox for `seconds`."""
    return f"That happens in {seconds} seconds. Say undo to stop it."
