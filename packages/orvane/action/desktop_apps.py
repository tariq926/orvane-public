"""The installed apps, from the freedesktop `.desktop` entries wherever the desktop keeps them.

Every machine has its own apps, so nothing is configured: the entries are read from the folders
the freedesktop standard names (`$XDG_DATA_HOME` and `$XDG_DATA_DIRS`, each with `applications/`)
and from Flatpak's and Snap's export folders, which a daemon's environment may leave out. An app
in an earlier folder hides the same app in a later one, as the desktop's own menus do.

`AppCatalog` keeps two views of them:

- `every()`: all of them, for the open tool, which resolves a name the user gave ("VLC", "the
  file manager") to the app's id with a budget of its own;
- `quick()`: at most `MAX_APPS`, for the reflex's instant path, whose budget is sized for that
  many. When there are more, graphical apps are kept before terminal tools.

`refresh()` rescans only when a folder's modification time changed (an app was installed or
removed). It reads files, so callers run it off the event loop; `current()`, which the reflex
calls for every utterance, never does.
"""

from __future__ import annotations

import configparser
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Final, final

from orvane.reflex.apps import (
    MAX_APPS,
    MAX_CATALOG_APPS,
    MAX_NAMES_PER_APP,
    AppEntry,
    AppResolutionFailure,
    AppResolver,
    ResolvedApp,
)
from orvane.reflex.budget import WorkBudget
from orvane.reflex.catalog import AppId
from orvane.reflex.errors import WorkBudgetExceededError
from orvane.reflex.normalize import tokenize

FLATPAK_SYSTEM: Final = Path("/var/lib/flatpak/exports/share")
SNAP: Final = Path("/var/lib/snapd/desktop")
NAME_BUDGET: Final = 2_000_000
"""Work one name may cost the open tool: a few hundred milliseconds at worst over thousands of
apps, which is small beside the model call that asked for it."""
_DISTRO_PREFIXES: Final = ("parrot-", "kali-")
"""Prefixes security distributions put on their tools' entries (`parrot-burpsuite`)."""
_CHANNELS: Final = frozenset({"esr", "stable", "beta", "nightly", "bin"})
"""Release channels a package name carries (`firefox-esr`), which are not what people say."""
_FILLER_FIRST: Final = frozenset({"the", "my", "a", "an"})
_FILLER_LAST: Final = frozenset({"app", "application", "program"})
_SEPARATORS: Final = re.compile(r"[-_]+")


@final
@dataclass(frozen=True, slots=True)
class DesktopApp:
    """One installed app: its id (the entry's file name), its names, where it is, and its kind."""

    app_id: AppId
    names: tuple[str, ...]
    path: Path
    terminal: bool


def application_dirs(environ: Mapping[str, str], *, home: Path) -> tuple[Path, ...]:
    """The folders desktop entries live in, most specific first, without repeats."""
    data_home = Path(environ.get("XDG_DATA_HOME") or home / ".local/share")
    data_dirs = [Path(part) for part in (environ.get("XDG_DATA_DIRS") or "").split(":") if part]
    if not data_dirs:
        data_dirs = [Path("/usr/local/share"), Path("/usr/share")]
    roots = [
        data_home,
        *data_dirs,
        home / ".local/share/flatpak/exports/share",
        FLATPAK_SYSTEM,
        SNAP,
    ]
    return tuple(dict.fromkeys(root / "applications" for root in roots))


def short_name(app_id: str) -> str:
    """What people call an app, from its id: the last dotted part, without a distro's prefix.

    `org.kde.dolphin` is "dolphin", `parrot-burpsuite` is "burpsuite", `libreoffice-writer` is
    "libreoffice writer", and a release channel is dropped: `firefox-esr` is "firefox".
    """
    last = app_id.rsplit(".", 1)[-1].lower()
    for prefix in _DISTRO_PREFIXES:
        if last.startswith(prefix) and len(last) > len(prefix):
            last = last[len(prefix) :]
    words = [part for part in _SEPARATORS.split(last) if part]
    while len(words) > 1 and words[-1] in _CHANNELS:
        words.pop()
    return " ".join(words)


def scan_desktop_apps(dirs: Sequence[Path]) -> tuple[DesktopApp, ...]:
    """Every openable app in `dirs`, ordered by id; an earlier folder's entry wins."""
    found: dict[str, DesktopApp] = {}
    for directory in dirs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.desktop")):
            if path.stem in found:
                continue
            app = _read_entry(path)
            if app is not None:
                found[path.stem] = app
    return tuple(found[stem] for stem in sorted(found))


def _read_entry(path: Path) -> DesktopApp | None:
    """The app `path` describes, or None if it is not a visible, runnable application."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(path, encoding="utf-8")
        entry = parser["Desktop Entry"]
    except (configparser.Error, KeyError, UnicodeDecodeError):
        return None
    if entry.get("Type", "Application") != "Application" or "Name" not in entry:
        return None
    if any(entry.get(key, "false").lower() == "true" for key in ("NoDisplay", "Hidden")):
        return None
    try_exec = entry.get("TryExec")
    if try_exec and shutil.which(try_exec) is None:
        return None
    names = _names(path.stem, entry.get("Name"), entry.get("GenericName"))
    try:
        app_id = AppId(path.stem)
        AppEntry(app_id, names)  # the names the resolver will accept
    except (ValueError, TypeError):
        return None
    return DesktopApp(app_id, names, path, entry.get("Terminal", "false").lower() == "true")


def _names(app_id: str, *given: str | None) -> tuple[str, ...]:
    """The entry's own names, then its short name, each once whatever its case."""
    seen: dict[str, str] = {}
    for name in (*given, short_name(app_id)):
        if name and name.strip() and name.strip().lower() not in seen:
            seen[name.strip().lower()] = name.strip()
    return tuple(seen.values())[:MAX_NAMES_PER_APP]


@final
@dataclass(frozen=True, slots=True)
class _Snapshot:
    """One scan's results."""

    every: AppResolver
    quick: AppResolver
    stamps: tuple[float | None, ...]
    names: Mapping[str, str]


@final
class AppCatalog:
    """The installed apps, rescanned when their folders change; see the module docstring."""

    def __init__(self, dirs: Sequence[Path]) -> None:
        """Scan `dirs` (most specific first) once. Blocking."""
        self._dirs = tuple(dirs)
        self._snapshot = self._scan()

    def current(self) -> AppResolver:
        """The reflex's view (`quick`); never blocks, so it can be read for every utterance."""
        return self._snapshot.quick

    def quick(self) -> AppResolver:
        """At most `MAX_APPS` apps, graphical ones first, for the reflex's budget."""
        return self._snapshot.quick

    def every(self) -> AppResolver:
        """Every installed app."""
        return self._snapshot.every

    def name_of(self, app_id: str) -> str:
        """The app's own name for display ("VLC media player"), or `app_id` if it is not known."""
        return self._snapshot.names.get(app_id, app_id)

    def refresh(self) -> bool:
        """Rescan if any folder changed since the last scan; return whether it did. Blocking."""
        if self._stamps() == self._snapshot.stamps:
            return False
        self._snapshot = self._scan()
        return True

    def app_id_for(self, name: str) -> str | None:
        """The id of the one app `name` means (its id, a name, or close to one), or None.

        Words like "the" before and "app" after are ignored. A name two apps share, or one too
        far from any, means none: the open tool then says it cannot find the app. A name not
        found rescans once if the folders changed, so an app installed a moment ago is found.
        Blocking.
        """
        found = self._resolve(name)
        if found is None and self.refresh():
            found = self._resolve(name)
        return found

    def _resolve(self, name: str) -> str | None:
        every = self._snapshot.every
        if _is_installed_id(name, every):
            return name
        words = _trimmed(tokenize(name))
        if not words:
            return None
        resolved = every.resolve_exact(words)
        if resolved is AppResolutionFailure.UNKNOWN:
            try:
                resolved = every.resolve_fuzzy(words, WorkBudget(NAME_BUDGET))
            except WorkBudgetExceededError:
                return None
        return resolved.app_id.value if isinstance(resolved, ResolvedApp) else None

    def _scan(self) -> _Snapshot:
        stamps = self._stamps()
        apps = scan_desktop_apps(self._dirs)[:MAX_CATALOG_APPS]
        entries = [AppEntry(app.app_id, app.names) for app in apps]
        # Graphical apps first, then terminal tools; each group in id order.
        useful = sorted(apps, key=lambda app: (app.terminal, app.app_id.value))[:MAX_APPS]
        quick = [AppEntry(app.app_id, app.names) for app in useful]
        every = AppResolver(entries, capacity=MAX_CATALOG_APPS)
        names = MappingProxyType({app.app_id.value: app.names[0] for app in apps})
        return _Snapshot(every, AppResolver(quick), stamps, names)

    def _stamps(self) -> tuple[float | None, ...]:
        """Each folder's modification time, or None if it does not exist."""
        stamps: list[float | None] = []
        for directory in self._dirs:
            try:
                stamps.append(directory.stat().st_mtime)
            except OSError:
                stamps.append(None)
        return tuple(stamps)


def _is_installed_id(name: str, resolver: AppResolver) -> bool:
    try:
        return AppId(name) in resolver.installed
    except ValueError:
        return False


def _trimmed(words: tuple[str, ...]) -> tuple[str, ...]:
    start, end = 0, len(words)
    while start < end and words[start] in _FILLER_FIRST:
        start += 1
    while end > start and words[end - 1] in _FILLER_LAST:
        end -= 1
    return words[start:end]
