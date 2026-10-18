"""Protocols for OS effects. Production adapters live in the daemon; tests use fakes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class FolderStore(Protocol):
    """Create and remove folders within an allowed root."""

    def create_folder(self, path: Path) -> None:
        """Create `path` and any missing parents.

        Raises:
            OSError: If the folder cannot be created.
        """
        ...

    def remove_folder(self, path: Path) -> None:
        """Remove an empty folder.

        Raises:
            OSError: If the folder is not empty or cannot be removed.
        """
        ...


class FileStore(Protocol):
    """Move files within an allowed root."""

    def move(self, source: Path, destination: Path) -> None:
        """Move `source` to `destination`.

        Raises:
            OSError: If either path is outside the allowed root or the move fails.
        """
        ...


class VolumeControl(Protocol):
    """Read and set the main audio output level."""

    def get_percent(self) -> int:
        """Return the current level from 0 to 100."""
        ...

    def set_percent(self, level: int) -> None:
        """Set the level from 0 to 100."""
        ...

    def is_muted(self) -> bool:
        """Return whether output is muted."""
        ...

    def set_muted(self, muted: bool) -> None:
        """Mute or unmute, remembering the last audible level for unmute."""
        ...


@dataclass(frozen=True, slots=True)
class LaunchReceipt:
    """What a launch started, so its postcondition knows what to look for.

    Attributes:
        desktop_entry: The desktop entry id that was launched.
        programs: Process names that show the app is running; empty when the entry starts
            through a wrapper (flatpak, snap, a shell) that names no checkable program.
        unit: The systemd scope the app was started in, so Orvane can tell it opened it and
            close it later; None when the app could not be started in its own scope.
    """

    desktop_entry: str
    programs: frozenset[str]
    unit: str | None = None


class AppLauncher(Protocol):
    """Launch an installed application by its desktop entry id."""

    def launch(self, app_id: str) -> LaunchReceipt:
        """Start the application and say what it started.

        Raises:
            OSError: If the app is unknown or cannot be started.
        """
        ...


@dataclass(frozen=True, slots=True)
class OpenedApp:
    """An app Orvane opened that is still running: its desktop id and the scope it runs in."""

    app_id: str
    unit: str


class OpenedApps(Protocol):
    """The apps Orvane itself opened, each in its own systemd scope, and closing them politely."""

    def running(self) -> tuple[OpenedApp, ...]:
        """The apps Orvane opened that are still running. Blocking."""
        ...

    def ask_to_close(self, unit: str, /) -> None:
        """Ask the windows of the app in `unit` to close, as their close button does. Blocking.

        Raises:
            OSError: The desktop cannot close windows this way; nothing was closed.
            ValueError: `unit` is not a scope Orvane opened.
        """
        ...

    def is_running(self, unit: str, /) -> bool:
        """Whether anything still runs in `unit`. Blocking."""
        ...


@dataclass(frozen=True, slots=True)
class NoOpenedApps:
    """Without systemd scopes, Orvane can tell no app it opened, so it closes none."""

    def running(self) -> tuple[OpenedApp, ...]:
        """None are known."""
        return ()

    def ask_to_close(self, _unit: str, /) -> None:
        """Nothing can be closed here.

        Raises:
            OSError: Always.
        """
        raise OSError("no app Orvane opened can be closed here")

    def is_running(self, _unit: str, /) -> bool:
        """Nothing Orvane opened is known to run."""
        return False


class AppNames(Protocol):
    """Turns what the user called an app ("VLC", "the file manager") into its desktop entry id."""

    def app_id_for(self, name: str, /) -> str | None:
        """The id of the one installed app `name` means, or None if there is not exactly one."""
        ...


@dataclass(frozen=True, slots=True)
class NoAppNames:
    """Knows no names: every name is passed to the launcher as the id it was given."""

    def app_id_for(self, _name: str, /) -> str | None:
        """None: no name is known."""
        return None


class ProcessProbe(Protocol):
    """Looks at the running processes of this machine."""

    def running(self, programs: frozenset[str]) -> bool:
        """Return whether a process of any of `programs` is running; never for an empty set."""
        ...


class NotesStore(Protocol):
    """Append short notes to the user's notes location, and discard them again."""

    def append(self, title: str, body: str) -> Path:
        """Write a note and return its path."""
        ...

    def discard(self, path: Path) -> Path:
        """Move the note at `path` to the Trash and return where it went.

        Raises:
            PermissionError: `path` is not a note file inside the notes folder.
            OSError: The note could not be moved.
        """
        ...


class Trash(Protocol):
    """The desktop's Trash, from which the user can restore what was put there."""

    def put(self, path: Path) -> Path:
        """Move `path` into the Trash and return its new location.

        Raises:
            OSError: The file could not be moved; nothing is left half-trashed.
        """
        ...


class HoldingArea(Protocol):
    """Where deleted paths wait, whole, until their Outbox countdown ends (ADR 0020)."""

    def hold(self, path: Path) -> Path:
        """Move `path` (a file, folder or link, never followed) here; return where it went.

        Raises:
            PermissionError: `path` is protected, or contains or lies inside a protected path.
            OSError: It could not be moved; nothing is left half-held.
        """
        ...

    def release(self, held: Path, original: Path) -> None:
        """Move `held` back to `original`.

        Raises:
            PermissionError: `held` is not something this area holds.
            FileExistsError: Something new is at `original`; it is never overwritten.
            OSError: It could not be moved back.
        """
        ...

    def purge(self, held: Path) -> None:
        """Permanently delete `held`.

        Raises:
            PermissionError: `held` is not something this area holds.
            OSError: It could not be deleted.
        """
        ...
