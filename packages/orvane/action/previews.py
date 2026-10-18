"""Previews: what an action will do and how reversible it is, in words safe to display.

A preview is what the user approves, so it must be accurate and plain: a sentence naming the
effect, then the consequence its reversibility class implies (R3 says outright that it cannot be
undone). Every value shown has its secrets hidden (the Secrets Shield) and its control
characters replaced, including terminal escape sequences that could repaint a screen or forge
text, since arguments may come from a model; long values are shortened.
"""

from __future__ import annotations

import math
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final

from pydantic import JsonValue

from orvane.action.manifest import ToolManifest
from orvane.action.types import Args
from orvane.common.secrets_shield import shield
from orvane.kernel.risk import Reversibility

MAX_VALUE_CHARS: Final = 60
_ELLIPSIS: Final = "…"


@dataclass(frozen=True, slots=True)
class Preview:
    """What the user is asked to approve.

    Attributes:
        summary: The effect, as one sentence without a full stop.
        consequence: How reversible it is, as one sentence.
    """

    summary: str
    consequence: str


def preview(manifest: ToolManifest, args: Args, *, home: Path, hold_s: float) -> Preview:
    """Describe running `manifest`'s tool with `args`.

    Args:
        manifest: The tool, for its reversibility and, when it has no sentence, its description.
        args: The exact arguments that will run.
        home: Shown as `~`, so paths read as the user thinks of them.
        hold_s: How long an R2 action waits in the Outbox.
    """
    describe = _SUMMARIES.get(manifest.id)
    if describe is None:
        summary = f"Run {manifest.id} ({_shown(manifest.description, limit=200)})"
    else:
        summary = describe(_Values(args, home))
    return Preview(summary=summary, consequence=_consequence(manifest.reversibility, hold_s))


def _consequence(reversibility: Reversibility, hold_s: float) -> str:
    match reversibility:
        case Reversibility.REVERSIBLE:
            return "You can undo this."
        case Reversibility.COMPENSABLE:
            return "You can undo this; Orvane will compensate for it."
        case Reversibility.DELAYABLE:
            return f"It waits {math.ceil(hold_s)} seconds in the Outbox, where undo cancels it."
        case Reversibility.IRREVERSIBLE:
            return "This cannot be undone."


@dataclass(frozen=True, slots=True)
class _Values:
    """The arguments, each read as safe display text."""

    args: Args
    home: Path

    def text(self, key: str) -> str:
        value = self.args.get(key)
        return _shown(value if isinstance(value, str) else _missing(value))

    def path(self, key: str) -> str:
        value = self.args.get(key)
        if not isinstance(value, str):
            return _shown(_missing(value))
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = self.home / path
        try:
            return _shown("~/" + str(path.relative_to(self.home)))
        except ValueError:
            return _shown(str(path))

    def number(self, key: str) -> int | None:
        value = self.args.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else None


def _missing(value: JsonValue) -> str:
    return "?" if value is None else str(value)


def _shown(text: str, *, limit: int = MAX_VALUE_CHARS) -> str:
    """Hide secrets, replace control and format characters, collapse line breaks, and shorten."""
    clean = "".join(
        " " if char in "\n\r\t" else "?" if unicodedata.category(char) in {"Cc", "Cf"} else char
        for char in shield(text)
    )
    return clean if len(clean) <= limit else clean[: limit - 1] + _ELLIPSIS


def _volume(values: _Values) -> str:
    muted = values.args.get("muted")
    if muted is True:
        return "Mute the sound"
    if muted is False:
        return "Unmute the sound"
    level, delta = values.number("level"), values.number("delta")
    if level is not None:
        return f"Set the volume to {level}%"
    if delta is not None:
        direction = "down" if delta < 0 else "up"
        return f"Turn the volume {direction} by {abs(delta)}%"
    return "Change the volume"


_SUMMARIES: Final[Mapping[str, Callable[[_Values], str]]] = MappingProxyType(
    {
        "files.create_folder": lambda v: f"Create the folder {v.path('path')}",
        "files.move": lambda v: f"Move {v.path('source')} to {v.path('destination')}",
        "files.delete": lambda v: f"Delete {v.path('path')} for good",
        "system.set_volume": _volume,
        "apps.open": lambda v: f"Open {v.text('app_id')}",
        "apps.close": lambda v: f"Close {v.text('app_id')} (only the copy Orvane opened)",
        "notes.create": lambda v: f'Write the note "{v.text("title")}"',
        "system.type_text": lambda v: f'Type "{v.text("text")}" into the focused window',
        "files.remove_empty_folder": lambda v: f"Remove the empty folder {v.path('path')}",
        "notes.trash": lambda v: f"Move the note {v.path('path')} to the Trash",
        "files.release": lambda v: f"Put {v.path('path')} back where it was",
    }
)
"""One sentence per tool; a tool without one is previewed by its manifest description."""
