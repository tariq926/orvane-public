"""Protocols for OS effects. Production adapters live in the daemon; tests use fakes."""

from __future__ import annotations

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


class AppLauncher(Protocol):
    """Launch an installed application by its desktop entry id."""

    def launch(self, app_id: str) -> None:
        """Start the application.

        Raises:
            OSError: If the app is unknown or cannot be started.
        """
        ...


class NotesStore(Protocol):
    """Append short notes to the user's notes location."""

    def append(self, title: str, body: str) -> Path:
        """Write a note and return its path."""
        ...
