"""Plain-language reports of actions that could not be confirmed (U5, spec u05).

Voice and the CLI say the same words, so what the user is told never depends on how they asked.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from orvane.action.types import Rollback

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
