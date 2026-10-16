"""Production adapters for the five tools on a Linux desktop."""

from __future__ import annotations

import configparser
import re
import shlex
import subprocess  # nosec B404 — fixed-argv OS helpers; never shell=True (AGENTS.md).
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from orvane.action.desktop_apps import DESKTOP_DIRS
from orvane.action.ports import LaunchReceipt

_VOLUME_RE: Final = re.compile(r"(\d+)%")
# Planner models invent dotted ids (e.g. web_browser.firefox); keep the last segment.
_DOTTED_TAIL: Final = re.compile(r"^[A-Za-z0-9_.-]+$")
_MIN_FUZZY_NEEDLE: Final = 4
_ENV_ASSIGNMENT: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Launchers that start some other program: the process to look for is not named in Exec.
_WRAPPERS: Final = frozenset(
    {"flatpak", "snap", "sh", "bash", "dash", "zsh", "xdg-open", "gtk-launch", "kioclient5"}
)
_COMM_CHARS: Final = 15
"""The kernel keeps only this many characters of a process name in `/proc/<pid>/comm`."""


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
    """Launches apps by freedesktop desktop-entry id via `gtk-launch` or `xdg-open`."""

    applications: Path

    def launch(self, app_id: str) -> LaunchReceipt:
        """Start the application identified by `app_id` and name the program it runs.

        Resolves planner-invented ids (``web_browser.firefox``) to a real ``.desktop`` stem
        under the configured applications dir and the standard freedesktop locations.

        Raises:
            FileNotFoundError: No matching desktop entry exists.
            OSError: The OS launcher failed after a desktop entry was found.
        """
        desktop = resolve_desktop_entry(app_id, primary=self.applications)
        if desktop is None:
            raise FileNotFoundError(f"no desktop entry for {app_id!r}")
        try:
            subprocess.run(  # nosec
                ["gtk-launch", desktop.stem],
                check=True,
                stderr=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            subprocess.run(["xdg-open", str(desktop)], check=True)  # nosec
        except subprocess.CalledProcessError as err:
            raise OSError(f"could not launch {desktop.stem}") from err
        return LaunchReceipt(desktop_entry=desktop.stem, programs=exec_programs(desktop))


def exec_programs(desktop: Path) -> frozenset[str]:
    """Return the process name a desktop entry's `Exec` line starts, if it names one.

    The line is split like a shell would (it is never run through one), leading `env` and
    `NAME=value` words are skipped, and the program's base name is returned. Entries that
    start through a wrapper (flatpak, snap, a shell) name no checkable program and give an
    empty set, so the launch is reported as unconfirmed rather than wrongly confirmed.
    """
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read(desktop, encoding="utf-8")
        line = parser["Desktop Entry"].get("Exec", "")
    except (configparser.Error, KeyError, UnicodeDecodeError):
        return frozenset()
    try:
        words = shlex.split(line)
    except ValueError:
        return frozenset()
    for word in words:
        if word == "env" or _ENV_ASSIGNMENT.match(word):
            continue
        program = Path(word).name
        return frozenset() if program in _WRAPPERS else frozenset({program})
    return frozenset()


@dataclass(frozen=True, slots=True)
class ProcProcessProbe:
    """Finds running programs through Linux `/proc`, by process name or first argument."""

    root: Path = Path("/proc")

    def running(self, programs: frozenset[str]) -> bool:
        """Return whether any process runs one of `programs`; see `ProcessProbe.running`."""
        if not programs:
            return False
        truncated = {program[:_COMM_CHARS] for program in programs}
        for entry in self.root.iterdir():
            if not entry.name.isdigit():
                continue
            comm, argv0 = _process_names(entry)
            if comm in truncated or argv0 in programs:
                return True
        return False


def _process_names(entry: Path) -> tuple[str, str]:
    """Return a process's kernel name and the base name of its first argument, or empty strings.

    A process can exit, or be another user's, between listing and reading; it is then skipped.
    """
    try:
        comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
        argv = (entry / "cmdline").read_bytes().split(b"\0", 1)[0]
    except OSError:
        return "", ""
    return comm, Path(argv.decode("utf-8", errors="replace")).name if argv else ""


def resolve_desktop_entry(app_id: str, *, primary: Path | None = None) -> Path | None:
    """Return the `.desktop` path for `app_id`, or None if nothing matches.

    Tries exact stem, then the last dotted segment, then a case-insensitive stem that
    contains the needle (so ``web_browser.firefox`` finds ``firefox-esr.desktop``).
    Each directory is searched fully before falling through to the next, so a test
    applications dir wins over the system store.
    """
    if not app_id or not _DOTTED_TAIL.fullmatch(app_id):
        return None
    candidates = _candidate_stems(app_id)
    needle = candidates[-1].lower()
    for directory in _search_dirs(primary):
        found = _resolve_in_directory(directory, candidates, needle)
        if found is not None:
            return found
    return None


def _resolve_in_directory(directory: Path, candidates: list[str], needle: str) -> Path | None:
    if not directory.is_dir():
        return None
    for stem in candidates:
        path = directory / f"{stem}.desktop"
        if path.is_file():
            return path
    # Short needles ("app") match too many entries; require a real name fragment.
    if len(needle) < _MIN_FUZZY_NEEDLE:
        return None
    matches = [path for path in directory.glob("*.desktop") if needle in path.stem.lower()]
    if not matches:
        return None
    exact = [path for path in matches if path.stem.lower() == needle]
    if len(exact) == 1:
        return exact[0]
    return sorted(matches, key=lambda path: (len(path.stem), path.stem))[0]


def _candidate_stems(app_id: str) -> list[str]:
    parts = [app_id]
    if "." in app_id:
        parts.append(app_id.rsplit(".", 1)[-1])
    # Preserve order, drop duplicates.
    return list(dict.fromkeys(parts))


def _search_dirs(primary: Path | None) -> tuple[Path, ...]:
    seen: list[Path] = []
    for directory in ((primary,) if primary is not None else ()) + DESKTOP_DIRS:
        if directory not in seen:
            seen.append(directory)
    return tuple(seen)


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
