"""Build an `AppResolver` from freedesktop `.desktop` entries."""

from __future__ import annotations

import configparser
from pathlib import Path

from orvane.reflex.apps import MAX_APPS, AppEntry, AppResolver
from orvane.reflex.catalog import AppId

DESKTOP_DIRS = (
    Path("/usr/share/applications"),
    Path.home() / ".local/share/applications",
)


def load_desktop_apps() -> AppResolver:
    """Return up to `MAX_APPS` installed applications."""
    apps: dict[str, AppEntry] = {}
    for directory in DESKTOP_DIRS:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.desktop")):
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                parser.read(path, encoding="utf-8")
                entry = parser["Desktop Entry"]
            except (configparser.Error, KeyError, UnicodeDecodeError):
                continue
            if entry.get("NoDisplay", "false").lower() == "true" or "Name" not in entry:
                continue
            names = tuple(dict.fromkeys(n for n in (entry["Name"], entry.get("GenericName")) if n))
            try:
                apps[path.stem] = AppEntry(AppId(path.stem), names[:2])
            except (ValueError, TypeError):
                continue
    ordered = [apps[key] for key in sorted(apps)[:MAX_APPS]]
    return AppResolver(tuple(ordered))
