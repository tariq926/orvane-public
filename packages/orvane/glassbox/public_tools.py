"""The tools a principal may invoke by name; every other tool is internal (a compensation)."""

from __future__ import annotations

from typing import Final

PUBLIC_TOOLS: Final = frozenset(
    {
        "files.create_folder",
        "files.move",
        "files.delete",
        "system.set_volume",
        "apps.open",
        "apps.close",
        "notes.create",
        "system.type_text",
    }
)
