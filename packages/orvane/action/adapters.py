"""Production adapters for the five tools on a Linux desktop."""

from __future__ import annotations

import configparser
import contextlib
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess  # nosec B404 — fixed-argv OS helpers; never shell=True (AGENTS.md).
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final
from urllib.parse import quote

from orvane.action.desktop_apps import application_dirs
from orvane.action.opened_apps import scoped
from orvane.action.ports import LaunchReceipt, Trash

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


_WPCTL_VOLUME: Final = re.compile(r"^Volume:\s+(\d+(?:\.\d+)?)(\s+\[MUTED\])?\s*$")
_WPCTL_SINK: Final = "@DEFAULT_AUDIO_SINK@"
COMMAND_TIMEOUT_S: Final = 5.0


def parse_wpctl_volume(output: str) -> tuple[int, bool]:
    """Read `wpctl get-volume` output (`Volume: 0.45`, maybe `[MUTED]`) as percent and mute.

    Raises:
        OSError: The output is not in that form, so the volume is unknown.
    """
    match = _WPCTL_VOLUME.match(output.strip())
    if match is None:
        raise OSError("wpctl reported no volume")
    return min(100, round(float(match.group(1)) * 100)), match.group(2) is not None


def _command_output(argv: list[str]) -> str:
    return subprocess.check_output(  # nosec B603 - fixed argv, no shell
        argv, text=True, stderr=subprocess.DEVNULL, timeout=COMMAND_TIMEOUT_S
    )


def _run_command(argv: list[str]) -> None:
    subprocess.run(  # nosec B603 - fixed argv, no shell
        argv,
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=COMMAND_TIMEOUT_S,
    )


@dataclass(slots=True)
class WirePlumberVolumeControl:
    """Reads and sets volume through `wpctl` (WirePlumber), the ladder's second volume method.

    Levels are set as exact fractions (`0.40`), never relative steps, so a retry can never
    apply a change twice.
    """

    output: Callable[[list[str]], str] = _command_output
    run: Callable[[list[str]], None] = _run_command
    _last_audible: int = 50

    def get_percent(self) -> int:
        """Return the default sink volume as a whole percent; 0 while muted."""
        level, muted = self._read()
        return 0 if muted else level

    def set_percent(self, level: int) -> None:
        """Set the default sink volume to `level` percent."""
        if level > 0:
            self._last_audible = level
        self.run(["wpctl", "set-volume", _WPCTL_SINK, f"{level / 100:.2f}"])

    def is_muted(self) -> bool:
        """Return whether the default sink is muted."""
        return self._read()[1]

    def set_muted(self, muted: bool) -> None:
        """Mute, or unmute and restore the last audible level, as `PulseVolumeControl` does."""
        if muted:
            level, _ = self._read()
            if level > 0:
                self._last_audible = level
            self.run(["wpctl", "set-mute", _WPCTL_SINK, "1"])
            return
        self.run(["wpctl", "set-mute", _WPCTL_SINK, "0"])
        self.set_percent(self._last_audible)

    def _read(self) -> tuple[int, bool]:
        return parse_wpctl_volume(self.output(["wpctl", "get-volume", _WPCTL_SINK]))


@dataclass(frozen=True, slots=True)
class GioAppLauncher:
    """Launches apps from their desktop file through `gio launch`, the second app method."""

    applications: Path
    run: Callable[[list[str]], None] = _run_command
    systemd_run: str | None = field(default_factory=lambda: shutil.which("systemd-run"))
    """Starts the app in its own scope, so Orvane knows it opened it; None starts it plainly."""

    def launch(self, app_id: str) -> LaunchReceipt:
        """Start the application identified by `app_id` and name the program it runs.

        Raises:
            FileNotFoundError: No matching desktop entry exists.
            OSError: `gio` failed or is missing.
        """
        desktop = resolve_desktop_entry(app_id, primary=self.applications)
        if desktop is None:
            raise FileNotFoundError("no desktop entry for that app")
        unit, command = scoped(
            desktop.stem, ("gio", "launch", str(desktop)), systemd_run=self.systemd_run
        )
        try:
            self.run(list(command))
        except subprocess.SubprocessError as err:
            raise OSError("gio could not launch it") from err
        return LaunchReceipt(desktop.stem, exec_programs(desktop), unit=unit)


@dataclass(frozen=True, slots=True)
class DesktopAppLauncher:
    """Launches apps by freedesktop desktop-entry id via `gtk-launch` or `xdg-open`."""

    applications: Path
    systemd_run: str | None = field(default_factory=lambda: shutil.which("systemd-run"))
    """Starts the app in its own scope, so Orvane knows it opened it; None starts it plainly."""

    def launch(self, app_id: str) -> LaunchReceipt:
        """Start the application identified by `app_id` and name the program it runs.

        Resolves planner-invented ids (``web_browser.firefox``) to a real ``.desktop`` stem
        under the configured applications dir and the standard freedesktop locations. The app
        starts in its own systemd scope (`opened_apps.scoped`) when systemd-run is available.

        Raises:
            FileNotFoundError: No matching desktop entry exists.
            OSError: The OS launcher failed after a desktop entry was found.
        """
        desktop = resolve_desktop_entry(app_id, primary=self.applications)
        if desktop is None:
            raise FileNotFoundError(f"no desktop entry for {app_id!r}")
        opener = (
            ("gtk-launch", desktop.stem)
            if shutil.which("gtk-launch")
            else ("xdg-open", str(desktop))
        )
        unit, command = scoped(desktop.stem, opener, systemd_run=self.systemd_run)
        try:
            subprocess.run(  # nosec
                list(command),
                check=True,
                stderr=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
            )
        except subprocess.CalledProcessError as err:
            raise OSError(f"could not launch {desktop.stem}") from err
        return LaunchReceipt(desktop.stem, exec_programs(desktop), unit=unit)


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
    """`primary` first, then the folders the catalog lists apps from (Flatpak and Snap too)."""
    standard = application_dirs(os.environ, home=Path.home())
    return tuple(dict.fromkeys(((primary,) if primary is not None else ()) + standard))


@dataclass(frozen=True, slots=True)
class LocalNotesStore:
    """Writes one markdown file per note under a directory in the user's home."""

    root: Path
    trash: Trash

    def append(self, title: str, body: str) -> Path:
        """Write a markdown note and return its path."""
        self.root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")
        safe = re.sub(r"[^\w.-]+", "-", title.strip())[:80] or "note"
        path = self.root / f"{stamp}-{safe}.md"
        path.write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
        return path

    def discard(self, path: Path) -> Path:
        """Move one note file to the Trash; see `NotesStore.discard`.

        The path is resolved, following symlinks, before it is checked, so neither `..` nor a
        link placed in the notes folder can reach a file outside it.
        """
        resolved = path.resolve()
        if resolved.parent != self.root.resolve() or not resolved.is_file():
            raise PermissionError("only a note file in the notes folder can be discarded")
        return self.trash.put(resolved)


def _local_now() -> datetime:
    """The local wall-clock time, which the Trash specification records."""
    return datetime.now().astimezone().replace(tzinfo=None)


_TRASH_MODE: Final = 0o700
_INFO_MODE: Final = 0o600
_MAX_TRASH_NAMES: Final = 1000


@dataclass(frozen=True, slots=True)
class FreedesktopTrash:
    """The home Trash of the freedesktop.org Trash specification (1.0).

    A trashed file moves to `files/` and gets a `.trashinfo` in `info/` recording where it came
    from, so the desktop's file manager can restore it. The info file is created first and
    exclusively, which reserves the name; if the move then fails, it is removed again.
    """

    root: Path
    now: Callable[[], datetime] = field(default=_local_now)

    def put(self, path: Path) -> Path:
        """Trash `path`; see `Trash.put`."""
        files, info = self.root / "files", self.root / "info"
        for folder in (self.root, files, info):
            folder.mkdir(mode=_TRASH_MODE, parents=True, exist_ok=True)
        name, record = self._reserve(info, path)
        try:
            path.rename(files / name)
        except OSError:
            record.unlink(missing_ok=True)
            raise
        return files / name

    def _reserve(self, info: Path, path: Path) -> tuple[str, Path]:
        """Create the `.trashinfo` under the first free name and return the name and the file."""
        text = (
            "[Trash Info]\n"
            f"Path={quote(str(path.absolute()), safe='/')}\n"
            f"DeletionDate={self.now().strftime('%Y-%m-%dT%H:%M:%S')}\n"
        )
        for attempt in range(1, _MAX_TRASH_NAMES + 1):
            name = path.name if attempt == 1 else f"{path.stem}.{attempt}{path.suffix}"
            record = info / f"{name}.trashinfo"
            try:
                descriptor = os.open(record, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _INFO_MODE)
            except FileExistsError:
                continue
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
            return name, record
        raise FileExistsError("no free name in the Trash")


HOLDING_PREFIX: Final = ".orvane-outbox-"
"""Holding folders on other filesystems are named this plus the user's uid, like `.Trash-uid`."""


def _device(path: Path) -> int:
    return os.lstat(path).st_dev


@dataclass(frozen=True, slots=True)
class LocalHoldingArea:
    """Private folders that hold deleted paths until they are purged or released.

    Each held path gets its own randomly named slot (`<area>/<slot>/<name>`), so names never
    collide and a slot is exactly one held object. Holding is a rename, which keeps the object
    whole, keeps its identity and never copies data, so it must stay on one filesystem:
    - a path on the data folder's filesystem is held in `root`;
    - a path on another filesystem is held in `<top>/.orvane-outbox-<uid>`, where `<top>` is
      the highest folder on that filesystem that is still inside `home` (as the freedesktop
      Trash keeps `.Trash-uid` per disk). That folder must be a real folder, owned by this
      user and private, or nothing is held there: on a shared disk, someone else could have
      planted it.

    `protected` paths (the Orvane data and config folders, holding the Ledger) and every holding
    folder can be neither held nor emptied by holding a folder that contains them. Mount points
    are never held. Release and purge act only on slots of these areas, whatever they are given.
    """

    root: Path
    protected: tuple[Path, ...] = ()
    home: Path | None = None
    """Bounds the per-filesystem holding folders; without it, only `root` is used."""
    device: Callable[[Path], int] = _device
    """The filesystem a path is on, without following a final link; replaced in tests."""
    uid: int = field(default_factory=os.getuid)

    @property
    def holding_name(self) -> str:
        """The name of this user's holding folder on another filesystem."""
        return f"{HOLDING_PREFIX}{self.uid}"

    def hold(self, path: Path) -> Path:
        """See `HoldingArea.hold`."""
        target = path.parent.resolve() / path.name
        self._refuse_protected(target)
        area = self._area_for(target)
        slot = area / secrets.token_hex(8)
        slot.mkdir(mode=_TRASH_MODE)
        try:
            target.rename(slot / target.name)
        except OSError:
            slot.rmdir()
            raise
        return slot / target.name

    def release(self, held: Path, original: Path) -> None:
        """See `HoldingArea.release`."""
        inside = self._inside(held)
        if os.path.lexists(original):
            raise FileExistsError("something new is at the original path")
        inside.rename(original)
        inside.parent.rmdir()

    def purge(self, held: Path) -> None:
        """See `HoldingArea.purge`."""
        inside = self._inside(held)
        if inside.is_dir() and not inside.is_symlink():
            shutil.rmtree(inside)
        else:
            inside.unlink()
        inside.parent.rmdir()

    def _area_for(self, target: Path) -> Path:
        """The holding folder on `target`'s filesystem, created private if it is missing.

        Raises:
            FileNotFoundError: Nothing is at `target`.
            PermissionError: `target` is a mount point or outside home, or the holding folder
                there is not this user's own private folder.
        """
        on = self.device(target)
        self.root.mkdir(mode=_TRASH_MODE, parents=True, exist_ok=True)
        if self.home is None or on == self.device(self.root):
            return self.root
        home = self.home.resolve()
        if home not in target.parents:
            raise PermissionError("that path is outside the home folder")
        top = target.parent
        if self.device(top) != on:
            raise PermissionError("a mount point cannot be deleted")
        while top != home and self.device(top.parent) == on:
            top = top.parent
        area = top / self.holding_name
        with contextlib.suppress(FileExistsError):
            area.mkdir(mode=_TRASH_MODE)
        self._require_private(area)
        return area

    def _require_private(self, area: Path) -> None:
        """Refuse a holding folder that is a link, not a folder, someone else's, or shared."""
        info = os.lstat(area)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != self.uid
            or info.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
        ):
            raise PermissionError("the holding folder on that disk is not private to this user")

    def _refuse_protected(self, target: Path) -> None:
        guarded = (self.root, *self.protected)
        for protected in (guarded_path.resolve() for guarded_path in guarded):
            if target == protected or protected in target.parents or target in protected.parents:
                raise PermissionError("that path is protected from deletion")
        if any(part.startswith(HOLDING_PREFIX) for part in target.parts):
            raise PermissionError("a holding folder is protected from deletion")

    def _inside(self, held: Path) -> Path:
        """Return `held` as the one object in a slot of this area, or refuse it.

        The slot is resolved before it is compared, so neither `..` nor a symlinked slot can
        point release or purge anywhere else; the object itself is never followed.
        """
        slot = held.parent.resolve()
        if held.name in {"", ".", ".."} or not self._is_area(slot.parent):
            raise PermissionError("that path is not in the holding area")
        return slot / held.name

    def _is_area(self, folder: Path) -> bool:
        """Whether `folder` is `root`, or this user's private holding folder inside home."""
        if folder == self.root.resolve():
            return True
        if self.home is None or folder.name != self.holding_name:
            return False
        if self.home.resolve() not in folder.parents:
            return False
        try:
            self._require_private(folder)
        except OSError:
            return False
        return True
