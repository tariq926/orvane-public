"""The five Phase 1 tools, implemented against injected ports."""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Self, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from orvane.action.errors import (
    CannotHoldError,
    CloseUnavailableError,
    ExecutionError,
    NotOpenedByOrvaneError,
    ProtectedPathError,
)
from orvane.action.ports import (
    AppLauncher,
    AppNames,
    FileStore,
    FolderStore,
    HoldingArea,
    NoAppNames,
    NoOpenedApps,
    NotesStore,
    OpenedApp,
    OpenedApps,
    VolumeControl,
)
from orvane.action.types import Args, ToolEffect, ToolInvocation

MAX_PATH_CHARS: Final = 4096
MAX_NOTE_TITLE_CHARS: Final = 200
MAX_NOTE_BODY_CHARS: Final = 32_768

_Model = TypeVar("_Model", bound=BaseModel)


def parse_args(model: type[_Model], args: Args) -> _Model:
    """Validate `args` strictly as `model`.

    Raises:
        ExecutionError: The arguments do not fit the model (its message never quotes them).
    """
    try:
        return model.model_validate(args, strict=True)
    except (ValidationError, ValueError):
        pass
    raise ExecutionError("invalid arguments")


def resolve_entry(root: Path, raw: str) -> Path:
    """Resolve the folder of `raw` under `root`, but not its last part, which may be a link.

    Deleting a link must delete the link, not what it points to; the folder holding it is still
    resolved, so `..` and links in the path cannot leave `root`.

    Raises:
        ExecutionError: The path names `root` itself, ends in `.` or `..`, or leaves `root`.
    """
    name = Path(raw).name
    if name in {"", ".", ".."} or raw.rstrip("/") in {"~", ""}:
        raise ExecutionError("that path cannot be deleted")
    folder = resolve_under(root, str(Path(raw).parent))
    return folder / name


def resolve_under(root: Path, raw: str) -> Path:
    """Resolve `raw` (absolute, `~`-relative or relative to `root`) and require it under `root`.

    Raises:
        ExecutionError: The path is too long or resolves outside `root`.
    """
    if len(raw) > MAX_PATH_CHARS:
        raise ExecutionError("path is too long")
    candidate = Path(raw).expanduser() if raw.startswith(("/", "~")) else (root / raw)
    resolved = candidate.resolve()
    root_resolved = root.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise ExecutionError("path is outside the allowed directory")
    return resolved


class CreateFolderArgs(BaseModel):
    """Arguments for `files.create_folder`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    path: str = Field(min_length=1, max_length=MAX_PATH_CHARS)


class MoveFileArgs(BaseModel):
    """Arguments for `files.move`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    source: str = Field(min_length=1, max_length=MAX_PATH_CHARS)
    destination: str = Field(min_length=1, max_length=MAX_PATH_CHARS)


class SetVolumeArgs(BaseModel):
    """Arguments for `system.set_volume`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    level: int | None = Field(default=None, ge=0, le=100)
    delta: int | None = Field(default=None, ge=-100, le=100)
    muted: bool | None = None

    @model_validator(mode="after")
    def _one_mode(self) -> Self:
        modes = sum(value is not None for value in (self.level, self.delta, self.muted))
        if modes != 1:
            raise ValueError("exactly one of level, delta, or muted is required")
        return self


_ID_WORDS: Final = re.compile(r"[\s._+-]+")


class OpenAppArgs(BaseModel):
    """Arguments for `apps.open`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    app_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._+-]*$")
    """The app's desktop entry id, or its name as the user said it ("VLC media player"). It is
    never run: only an installed app it resolves to is launched."""


class CloseAppArgs(BaseModel):
    """Arguments for `apps.close`: as for `apps.open`, the app's id or its name."""

    model_config = ConfigDict(extra="forbid", strict=True)

    app_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._+-]*$")


def _opened_by_words(name: str, running: Sequence[OpenedApp]) -> str | None:
    """The one app Orvane opened whose id holds every word of `name` ("firefox", firefox-esr).

    Only the few apps Orvane opened are compared, so a loose match cannot reach anything else;
    words that fit two of them fit neither.
    """
    words = set(_ID_WORDS.split(name.lower())) - {""}
    fits = {app.app_id for app in running if words <= set(_ID_WORDS.split(app.app_id.lower()))}
    return fits.pop() if words and len(fits) == 1 else None


class DeleteArgs(BaseModel):
    """Arguments for `files.delete`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    path: str = Field(min_length=1, max_length=MAX_PATH_CHARS)


class ReleaseArgs(BaseModel):
    """Arguments for `files.release`, the cancel of `files.delete`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    held: str = Field(min_length=1, max_length=MAX_PATH_CHARS)
    path: str = Field(min_length=1, max_length=MAX_PATH_CHARS)


class PurgeArgs(BaseModel):
    """Arguments for `files.purge`, the commit of `files.delete`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    held: str = Field(min_length=1, max_length=MAX_PATH_CHARS)


class TrashNoteArgs(BaseModel):
    """Arguments for `notes.trash`, the undo of `notes.create`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    path: str = Field(min_length=1, max_length=MAX_PATH_CHARS)


class CreateNoteArgs(BaseModel):
    """Arguments for `notes.create`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: str = Field(min_length=1, max_length=MAX_NOTE_TITLE_CHARS)
    body: str = Field(min_length=1, max_length=MAX_NOTE_BODY_CHARS)


@dataclass(frozen=True, slots=True)
class BuiltinTools:
    """Handlers for the shipped tools, bound to one set of ports."""

    folders: FolderStore
    files: FileStore
    volume: VolumeControl
    apps: AppLauncher
    notes: NotesStore
    home: Path
    holding: HoldingArea
    app_names: AppNames = field(default_factory=NoAppNames)
    """How `apps.open` and `apps.close` turn an app's name into its id."""
    opened: OpenedApps = field(default_factory=NoOpenedApps)
    """The apps Orvane opened, which are the only ones `apps.close` closes."""

    async def files_create_folder(self, args: Args) -> ToolEffect:
        """Create a folder under the configured home directory."""
        parsed, target = self._folder(args)
        if target.exists():
            raise ExecutionError("a file or folder already exists at that path")
        self.folders.create_folder(target)
        undo = ToolInvocation("files.remove_empty_folder", {"path": parsed.path})
        return ToolEffect({"path": str(target)}, undo=undo)

    async def files_remove_empty_folder(self, args: Args) -> ToolEffect:
        """Remove an empty folder (compensation for create)."""
        _, target = self._folder(args)
        self.folders.remove_folder(target)
        return ToolEffect({"path": str(target), "removed": True})

    async def files_move(self, args: Args) -> ToolEffect:
        """Move a file or folder within the home directory."""
        parsed, source, destination = self._move(args)
        if not source.exists():
            raise ExecutionError("source does not exist")
        self.files.move(source, destination)
        undo = ToolInvocation(
            "files.move",
            {"source": parsed.destination, "destination": parsed.source},
        )
        return ToolEffect({"source": str(source), "destination": str(destination)}, undo=undo)

    async def system_set_volume(self, args: Args) -> ToolEffect:
        """Set, adjust, or mute the audio volume."""
        parsed = parse_args(SetVolumeArgs, args)
        if parsed.muted is not None:
            was_muted = self.volume.is_muted()
            previous = self.volume.get_percent()
            self.volume.set_muted(parsed.muted)
            if parsed.muted:
                undo = ToolInvocation("system.set_volume", {"level": previous})
                return ToolEffect({"muted": True, "previous": previous}, undo=undo)
            # Unmuting an audible output changes nothing, so its undo changes nothing either; it
            # still has one, so "undo that" reverses it rather than refusing.
            unmute_undo = ToolInvocation("system.set_volume", {"muted": was_muted})
            return ToolEffect(
                {"muted": False, "level": self.volume.get_percent()}, undo=unmute_undo
            )
        previous = self.volume.get_percent()
        if parsed.level is not None:
            target = parsed.level
        elif parsed.delta is not None:
            target = max(0, min(100, previous + parsed.delta))
        else:
            raise ExecutionError("invalid arguments")
        self.volume.set_percent(target)
        undo = ToolInvocation("system.set_volume", {"level": previous})
        return ToolEffect({"level": target, "previous": previous}, undo=undo)

    async def apps_open(self, args: Args) -> ToolEffect:
        """Launch an installed application."""
        parsed = parse_args(OpenAppArgs, args)
        # Resolving a name can rescan the installed apps, which reads files.
        app_id = await asyncio.to_thread(self.app_names.app_id_for, parsed.app_id) or parsed.app_id
        try:
            receipt = self.apps.launch(app_id)
        except OSError as err:
            raise ExecutionError("could not open that application") from err
        result: dict[str, object] = {
            "app_id": parsed.app_id,
            "desktop_entry": receipt.desktop_entry,
            "programs": sorted(receipt.programs),
        }
        return ToolEffect(result)

    async def notes_create(self, args: Args) -> ToolEffect:
        """Write a note file under the Orvane notes directory."""
        parsed = parse_args(CreateNoteArgs, args)
        path = self.notes.append(parsed.title, parsed.body)
        undo = ToolInvocation("notes.trash", {"path": str(path)})
        return ToolEffect({"path": str(path), "title": parsed.title}, undo=undo)

    async def notes_trash(self, args: Args) -> ToolEffect:
        """Move a note Orvane wrote to the Trash (compensation for create).

        The notes store refuses anything but a note file in its own folder, whatever the
        arguments say, so a corrupted or forged undo record cannot discard other files.
        """
        parsed = parse_args(TrashNoteArgs, args)
        trashed = self.notes.discard(Path(parsed.path))
        return ToolEffect({"path": parsed.path, "trashed": str(trashed)})

    async def files_delete(self, args: Args) -> ToolEffect:
        """Hold a file or folder in the Outbox; it is deleted when the countdown ends.

        The effect now is reversible (the path is moved into the holding area); the commit
        deletes it for good and the undo, before then, moves it back (ADR 0020).
        """
        target = self._delete_target(args)
        if not await asyncio.to_thread(os.path.lexists, target):
            raise ExecutionError("there is nothing at that path")
        refusal: ExecutionError | None = None
        try:
            held = await asyncio.to_thread(self.holding.hold, target)
        except PermissionError:
            refusal = ProtectedPathError("that path is protected from deletion")
        except OSError:
            refusal = CannotHoldError("it could not be held for undo, so it was not deleted")
        if refusal is not None:
            # Raised outside the handlers so it chains nothing: an OSError names the path.
            raise refusal
        return ToolEffect(
            {"path": str(target), "held": str(held)},
            undo=ToolInvocation("files.release", {"held": str(held), "path": str(target)}),
            commit=ToolInvocation("files.purge", {"held": str(held)}),
        )

    async def files_release(self, args: Args) -> ToolEffect:
        """Put a held path back where it was (the cancel of a delete)."""
        parsed = parse_args(ReleaseArgs, args)
        original = resolve_entry(self.home, parsed.path)
        await asyncio.to_thread(self.holding.release, Path(parsed.held), original)
        return ToolEffect({"path": str(original), "held": parsed.held})

    async def files_purge(self, args: Args) -> ToolEffect:
        """Permanently delete a held path (the commit of a delete)."""
        parsed = parse_args(PurgeArgs, args)
        await asyncio.to_thread(self.holding.purge, Path(parsed.held))
        return ToolEffect({"held": parsed.held})

    async def apps_close(self, args: Args) -> ToolEffect:
        """Close the windows of an app Orvane opened, politely; never an app the user opened.

        Raises:
            NotOpenedByOrvaneError: No running copy of that app was opened by Orvane.
            CloseUnavailableError: The desktop cannot close it the way its close button does.
        """
        parsed, app_id, units = await asyncio.to_thread(self._closable, args)
        failed = False
        for unit in units:
            try:
                await asyncio.to_thread(self.opened.ask_to_close, unit)
            except (OSError, ValueError):
                failed = True
                break
        if failed:
            raise CloseUnavailableError("the desktop could not close it politely")
        return ToolEffect({"app_id": parsed.app_id, "desktop_entry": app_id, "units": units})

    def _closable(self, args: Args) -> tuple[CloseAppArgs, str, list[str]]:
        """The app `args` names and the scopes Orvane opened it in. Blocking.

        Raises:
            NotOpenedByOrvaneError: No running copy of it was opened by Orvane.
        """
        parsed = parse_args(CloseAppArgs, args)
        running = self.opened.running()
        app_id = self.app_names.app_id_for(parsed.app_id) or _opened_by_words(
            parsed.app_id, running
        )
        units = [app.unit for app in running if app.app_id == app_id]
        if not units:
            raise NotOpenedByOrvaneError("Orvane did not open that app")
        return parsed, app_id or parsed.app_id, units

    def admissions(self) -> dict[str, Callable[[Args], Awaitable[None]]]:
        """Each tool's admission check: the same parsing and containment its handler applies.

        They read the filesystem only to resolve links and change nothing, so they can run
        before an approval card is shown; what exists at a path is still checked at run time.
        """

        def check(parse: Callable[[Args], object]) -> Callable[[Args], Awaitable[None]]:
            async def admit(args: Args) -> None:
                await asyncio.to_thread(parse, args)

            return admit

        return {
            "files.create_folder": check(self._folder),
            "files.remove_empty_folder": check(self._folder),
            "files.move": check(self._move),
            "system.set_volume": check(lambda args: parse_args(SetVolumeArgs, args)),
            "apps.open": check(lambda args: parse_args(OpenAppArgs, args)),
            # Refused before any approval card: Orvane never asks to close what it did not open.
            "apps.close": check(self._closable),
            "notes.create": check(lambda args: parse_args(CreateNoteArgs, args)),
            "notes.trash": check(lambda args: parse_args(TrashNoteArgs, args)),
            "files.delete": check(self._delete_target),
            "files.release": check(self._released),
            "files.purge": check(lambda args: parse_args(PurgeArgs, args)),
        }

    def _folder(self, args: Args) -> tuple[CreateFolderArgs, Path]:
        parsed = parse_args(CreateFolderArgs, args)
        return parsed, resolve_under(self.home, parsed.path)

    def _move(self, args: Args) -> tuple[MoveFileArgs, Path, Path]:
        parsed = parse_args(MoveFileArgs, args)
        source = resolve_under(self.home, parsed.source)
        return parsed, source, resolve_under(self.home, parsed.destination)

    def _delete_target(self, args: Args) -> Path:
        return resolve_entry(self.home, parse_args(DeleteArgs, args).path)

    def _released(self, args: Args) -> Path:
        return resolve_entry(self.home, parse_args(ReleaseArgs, args).path)
