"""The five Phase 1 tools, implemented against injected ports."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from orvane.action.errors import ExecutionError
from orvane.action.ports import (
    AppLauncher,
    FileStore,
    FolderStore,
    HoldingArea,
    NotesStore,
    VolumeControl,
)
from orvane.action.types import Args, ToolEffect, ToolInvocation

MAX_PATH_CHARS: Final = 4096
MAX_NOTE_TITLE_CHARS: Final = 200
MAX_NOTE_BODY_CHARS: Final = 32_768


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


class OpenAppArgs(BaseModel):
    """Arguments for `apps.open`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    app_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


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

    async def files_create_folder(self, args: Args) -> ToolEffect:
        """Create a folder under the configured home directory."""
        try:
            parsed = CreateFolderArgs.model_validate(args, strict=True)
        except ValidationError as err:
            raise ExecutionError("invalid arguments") from err
        target = resolve_under(self.home, parsed.path)
        if target.exists():
            raise ExecutionError("a file or folder already exists at that path")
        self.folders.create_folder(target)
        undo = ToolInvocation("files.remove_empty_folder", {"path": parsed.path})
        return ToolEffect({"path": str(target)}, undo=undo)

    async def files_remove_empty_folder(self, args: Args) -> ToolEffect:
        """Remove an empty folder (compensation for create)."""
        try:
            parsed = CreateFolderArgs.model_validate(args, strict=True)
        except ValidationError as err:
            raise ExecutionError("invalid arguments") from err
        target = resolve_under(self.home, parsed.path)
        self.folders.remove_folder(target)
        return ToolEffect({"path": str(target), "removed": True})

    async def files_move(self, args: Args) -> ToolEffect:
        """Move a file or folder within the home directory."""
        try:
            parsed = MoveFileArgs.model_validate(args, strict=True)
        except ValidationError as err:
            raise ExecutionError("invalid arguments") from err
        source = resolve_under(self.home, parsed.source)
        destination = resolve_under(self.home, parsed.destination)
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
        try:
            parsed = SetVolumeArgs.model_validate(args, strict=True)
        except (ValidationError, ValueError) as err:
            raise ExecutionError("invalid arguments") from err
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
        try:
            parsed = OpenAppArgs.model_validate(args, strict=True)
        except ValidationError as err:
            raise ExecutionError("invalid arguments") from err
        try:
            receipt = self.apps.launch(parsed.app_id)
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
        try:
            parsed = CreateNoteArgs.model_validate(args, strict=True)
        except ValidationError as err:
            raise ExecutionError("invalid arguments") from err
        path = self.notes.append(parsed.title, parsed.body)
        undo = ToolInvocation("notes.trash", {"path": str(path)})
        return ToolEffect({"path": str(path), "title": parsed.title}, undo=undo)

    async def notes_trash(self, args: Args) -> ToolEffect:
        """Move a note Orvane wrote to the Trash (compensation for create).

        The notes store refuses anything but a note file in its own folder, whatever the
        arguments say, so a corrupted or forged undo record cannot discard other files.
        """
        try:
            parsed = TrashNoteArgs.model_validate(args, strict=True)
        except ValidationError as err:
            raise ExecutionError("invalid arguments") from err
        trashed = self.notes.discard(Path(parsed.path))
        return ToolEffect({"path": parsed.path, "trashed": str(trashed)})

    async def files_delete(self, args: Args) -> ToolEffect:
        """Hold a file or folder in the Outbox; it is deleted when the countdown ends.

        The effect now is reversible (the path is moved into the holding area); the commit
        deletes it for good and the undo, before then, moves it back (ADR 0020).
        """
        try:
            parsed = DeleteArgs.model_validate(args, strict=True)
        except ValidationError as err:
            raise ExecutionError("invalid arguments") from err
        target = resolve_entry(self.home, parsed.path)
        if not await asyncio.to_thread(os.path.lexists, target):
            raise ExecutionError("there is nothing at that path")
        held = await asyncio.to_thread(self.holding.hold, target)
        return ToolEffect(
            {"path": str(target), "held": str(held)},
            undo=ToolInvocation("files.release", {"held": str(held), "path": str(target)}),
            commit=ToolInvocation("files.purge", {"held": str(held)}),
        )

    async def files_release(self, args: Args) -> ToolEffect:
        """Put a held path back where it was (the cancel of a delete)."""
        try:
            parsed = ReleaseArgs.model_validate(args, strict=True)
        except ValidationError as err:
            raise ExecutionError("invalid arguments") from err
        original = resolve_entry(self.home, parsed.path)
        await asyncio.to_thread(self.holding.release, Path(parsed.held), original)
        return ToolEffect({"path": str(original), "held": parsed.held})

    async def files_purge(self, args: Args) -> ToolEffect:
        """Permanently delete a held path (the commit of a delete)."""
        try:
            parsed = PurgeArgs.model_validate(args, strict=True)
        except ValidationError as err:
            raise ExecutionError("invalid arguments") from err
        await asyncio.to_thread(self.holding.purge, Path(parsed.held))
        return ToolEffect({"held": parsed.held})
