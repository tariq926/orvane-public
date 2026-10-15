"""Production adapters for the five tools on a Linux desktop."""

from __future__ import annotations

import re
import subprocess  # nosec B404 — fixed-argv OS helpers; never shell=True (AGENTS.md).
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

_VOLUME_RE: Final = re.compile(r"(\d+)%")


@dataclass(frozen=True, slots=True)
class LocalFolderStore:
    """Creates and removes directories using the real filesystem."""

    def create_folder(self, path: Path) -> None:
        """Create `path` and any missing parents."""
        path.mkdir(parents=True, exist_ok=False)

    def remove_folder(self, path: Path) -> None:
        """Remove an empty folder at `path`."""
        path.rmdir()


@dataclass(frozen=True, slots=True)
class LocalFileStore:
    """Moves paths atomically where the OS allows."""

    def move(self, source: Path, destination: Path) -> None:
        """Move `source` to `destination`."""
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.replace(destination)


@dataclass(slots=True)
class PulseVolumeControl:
    """Reads and sets volume through `pactl` (PipeWire/PulseAudio)."""

    _last_audible: int = 50

    def get_percent(self) -> int:
        """Return the current sink volume as a whole percent."""
        output = subprocess.check_output(
            ["pactl", "get-sink-volume", "@DEFAULT_SINK@"], text=True, stderr=subprocess.DEVNULL
        )  # nosec
        match = _VOLUME_RE.search(output)
        if match is None:
            return 0
        return min(100, int(match.group(1)))

    def set_percent(self, level: int) -> None:
        """Set the default sink volume to `level` percent."""
        if level > 0:
            self._last_audible = level
        subprocess.run(
            ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{level}%"],
            check=True,
            stderr=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )  # nosec

    def is_muted(self) -> bool:
        """Return whether the default sink is muted."""
        output = subprocess.check_output(
            ["pactl", "get-sink-mute", "@DEFAULT_SINK@"], text=True, stderr=subprocess.DEVNULL
        )  # nosec
        return "yes" in output.lower()

    def set_muted(self, muted: bool) -> None:
        """Mute or restore the last audible level."""
        if muted:
            current = self.get_percent()
            if current > 0:
                self._last_audible = current
            subprocess.run(
                ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1"],
                check=True,
                stderr=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
            )  # nosec
            return
        subprocess.run(
            ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"],
            check=True,
            stderr=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
        )  # nosec
        self.set_percent(self._last_audible)


@dataclass(frozen=True, slots=True)
class DesktopAppLauncher:
    """Launches apps with `gtk-launch` when available, otherwise `xdg-open` on the .desktop file."""

    applications: Path

    def launch(self, app_id: str) -> None:
        """Start the application identified by `app_id`."""
        desktop = self.applications / f"{app_id}.desktop"
        if desktop.is_file():
            subprocess.run(["xdg-open", str(desktop)], check=True)  # nosec
            return
        subprocess.run(["gtk-launch", app_id], check=True)  # nosec


@dataclass(frozen=True, slots=True)
class LocalNotesStore:
    """Writes one markdown file per note under a directory in the user's home."""

    root: Path

    def append(self, title: str, body: str) -> Path:
        """Write a markdown note and return its path."""
        self.root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")
        safe = re.sub(r"[^\w.-]+", "-", title.strip())[:80] or "note"
        path = self.root / f"{stamp}-{safe}.md"
        path.write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
        return path
