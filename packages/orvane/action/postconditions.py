"""Postconditions: how each tool proves it did what it said (U5, ADR 0018).

A `Postcondition` runs in two steps around the action. `prepare` runs first and records what the
check will need from before the action (for a move, which filesystem object the source is); the
`PendingCheck` it returns runs after, against the real system, and raises `VerificationError`
when the effect is not there. Nothing here trusts the handler's own result beyond the paths and
names it reports: each check reads the state back.

Checks that touch the filesystem or a subprocess run in a worker thread, so the event loop never
blocks. Failure messages are fixed strings: they reach the Ledger and logs, so they never quote
paths, arguments or other user content.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol, final

from pydantic import ValidationError

from orvane.action.builtins import (
    CreateNoteArgs,
    DeleteArgs,
    MoveFileArgs,
    ReleaseArgs,
    SetVolumeArgs,
    resolve_entry,
    resolve_under,
)
from orvane.action.errors import ExecutionError, VerificationError
from orvane.action.ports import NoOpenedApps, OpenedApps, ProcessProbe, VolumeControl
from orvane.action.types import Args
from orvane.action.typing import parse_type_text_args

Result = Mapping[str, object]
Sleep = Callable[[float], Awaitable[None]]

APP_START_POLL_S: Final = 0.1
APP_START_POLLS: Final = 30
"""How often `apps.open` looks for the started process: 30 looks over about 3 seconds."""
APP_CLOSE_POLLS: Final = 50
"""How often `apps.close` looks for the app to have gone: 50 looks over about 5 seconds."""
_NOTE_READ_LIMIT: Final = 1 << 20
"""Notes hold at most 32 KiB of body; reading 1 MiB covers any note Orvane wrote."""


class PendingCheck(Protocol):
    """The second half of a postcondition, run once the action has happened."""

    async def confirm(self, result: Result) -> None:
        """Check the action's effect against the real system.

        Raises:
            VerificationError: The effect is not there.
        """
        ...


class Postcondition(Protocol):
    """One tool's declared postcondition, made executable."""

    async def prepare(self, args: Args) -> PendingCheck:
        """Record what the check needs from before the action.

        Raises:
            ExecutionError: The arguments cannot be acted on, so nothing should run.
        """
        ...


ResultCheck = Callable[[Args, Result], Awaitable[None]]


@final
@dataclass(frozen=True, slots=True)
class _AfterOnly:
    """A pending check that needs nothing from before the action but its arguments."""

    check: ResultCheck
    args: Args

    async def confirm(self, result: Result) -> None:
        await self.check(self.args, result)


def _result_path(result: Result, key: str) -> Path:
    value = result.get(key)
    if not isinstance(value, str) or not value:
        raise VerificationError("the tool did not report the path it changed")
    return Path(value)


@final
@dataclass(frozen=True, slots=True)
class FolderCreated:
    """`files.create_folder`: the returned path is a directory."""

    async def prepare(self, args: Args) -> PendingCheck:
        """See `Postcondition.prepare`; nothing is needed from before."""
        return _AfterOnly(self._check, args)

    @staticmethod
    async def _check(_args: Args, result: Result) -> None:
        if not await asyncio.to_thread(_result_path(result, "path").is_dir):
            raise VerificationError("the folder was not created")


@final
@dataclass(frozen=True, slots=True)
class FolderRemoved:
    """`files.remove_empty_folder`: nothing exists at the returned path."""

    async def prepare(self, args: Args) -> PendingCheck:
        """See `Postcondition.prepare`; nothing is needed from before."""
        return _AfterOnly(self._check, args)

    @staticmethod
    async def _check(_args: Args, result: Result) -> None:
        if await asyncio.to_thread(os.path.lexists, _result_path(result, "path")):
            raise VerificationError("the folder was not removed")


_Identity = tuple[int, int]
"""A filesystem object's device and inode: kept by a rename, new for a copy."""


def _identity(path: Path) -> _Identity | None:
    try:
        status = path.lstat()
    except FileNotFoundError:
        return None
    return status.st_dev, status.st_ino


@final
@dataclass(frozen=True, slots=True)
class _MovePending:
    before: _Identity | None

    async def confirm(self, result: Result) -> None:
        source = _result_path(result, "source")
        destination = _result_path(result, "destination")
        if self.before is None:
            raise VerificationError("there was nothing at the source to move")
        if await asyncio.to_thread(os.path.lexists, source):
            raise VerificationError("the source is still there after the move")
        if await asyncio.to_thread(_identity, destination) != self.before:
            raise VerificationError("the destination is not what was moved")


@final
@dataclass(frozen=True, slots=True)
class PathMoved:
    """`files.move`: the source is gone and the destination is the very object that was moved.

    Device and inode identify the object. A rename keeps both, so the check is exact for files
    and folders of any size and never reads their contents; a copy, or anything else that put a
    look-alike at the destination, fails it.
    """

    home: Path

    async def prepare(self, args: Args) -> PendingCheck:
        """Record which object the source is.

        Raises:
            ExecutionError: The arguments are invalid or the source is outside the home folder.
        """
        parsed: MoveFileArgs | None = None
        with suppress(ValidationError):
            parsed = MoveFileArgs.model_validate(args, strict=True)
        if parsed is None:
            raise ExecutionError("invalid arguments")
        source = resolve_under(self.home, parsed.source)
        return _MovePending(await asyncio.to_thread(_identity, source))


@final
@dataclass(frozen=True, slots=True)
class _RelocatedPending:
    """The object identified by `before` must have left `from_key` and be at `to_key` now."""

    before: _Identity | None
    from_key: str
    to_key: str

    async def confirm(self, result: Result) -> None:
        if self.before is None:
            raise VerificationError("there was nothing there to move")
        if await asyncio.to_thread(os.path.lexists, _result_path(result, self.from_key)):
            raise VerificationError("it is still where it was")
        if await asyncio.to_thread(_identity, _result_path(result, self.to_key)) != self.before:
            raise VerificationError("what arrived is not what left")


@final
@dataclass(frozen=True, slots=True)
class PathHeld:
    """`files.delete`: the path is gone and the very same object is in the holding area."""

    home: Path

    async def prepare(self, args: Args) -> PendingCheck:
        """Record which object is at the path.

        Raises:
            ExecutionError: The arguments are invalid or the path leaves the home folder.
        """
        parsed: DeleteArgs | None = None
        with suppress(ValidationError):
            parsed = DeleteArgs.model_validate(args, strict=True)
        if parsed is None:
            raise ExecutionError("invalid arguments")
        target = resolve_entry(self.home, parsed.path)
        return _RelocatedPending(await asyncio.to_thread(_identity, target), "path", "held")


@final
@dataclass(frozen=True, slots=True)
class PathReleased:
    """`files.release`: the held object is back at its path, as itself, and no longer held."""

    async def prepare(self, args: Args) -> PendingCheck:
        """Record which object is held.

        Raises:
            ExecutionError: The arguments are invalid.
        """
        parsed: ReleaseArgs | None = None
        with suppress(ValidationError):
            parsed = ReleaseArgs.model_validate(args, strict=True)
        if parsed is None:
            raise ExecutionError("invalid arguments")
        held = Path(parsed.held)
        return _RelocatedPending(await asyncio.to_thread(_identity, held), "held", "path")


@final
@dataclass(frozen=True, slots=True)
class PathPurged:
    """`files.purge`: nothing of the held path remains."""

    async def prepare(self, args: Args) -> PendingCheck:
        """See `Postcondition.prepare`; nothing is needed from before."""
        return _AfterOnly(self._check, args)

    @staticmethod
    async def _check(_args: Args, result: Result) -> None:
        if await asyncio.to_thread(os.path.lexists, _result_path(result, "held")):
            raise VerificationError("the held path is still there")


@final
@dataclass(frozen=True, slots=True)
class VolumeApplied:
    """`system.set_volume`: reading the mixer back gives the new level or mute state."""

    volume: VolumeControl

    async def prepare(self, args: Args) -> PendingCheck:
        """See `Postcondition.prepare`; nothing is needed from before."""
        return _AfterOnly(self._check, args)

    async def _check(self, args: Args, result: Result) -> None:
        parsed: SetVolumeArgs | None = None
        with suppress(ValidationError):
            parsed = SetVolumeArgs.model_validate(args, strict=True)
        if parsed is None:
            raise VerificationError("the volume request cannot be checked")
        if parsed.muted is not None:
            if await asyncio.to_thread(self.volume.is_muted) is not parsed.muted:
                raise VerificationError("the output mute state did not change")
            return
        target = result.get("level")
        if not isinstance(target, int) or isinstance(target, bool):
            raise VerificationError("the tool did not report the level it set")
        if await asyncio.to_thread(self.volume.get_percent) != target:
            raise VerificationError("the volume does not match the requested level")


@final
@dataclass(frozen=True, slots=True)
class AppRunning:
    """`apps.open`: a process of the launched program is running.

    Launching only starts the program, so the check looks for it a bounded number of times. An
    app that was already running counts: a single-instance app hands the request to it.
    """

    processes: ProcessProbe
    sleep: Sleep = asyncio.sleep
    polls: int = APP_START_POLLS
    interval_s: float = APP_START_POLL_S

    async def prepare(self, args: Args) -> PendingCheck:
        """See `Postcondition.prepare`; nothing is needed from before."""
        return _AfterOnly(self._check, args)

    async def _check(self, _args: Args, result: Result) -> None:
        programs = _programs(result)
        for attempt in range(self.polls):
            if await asyncio.to_thread(self.processes.running, programs):
                return
            if attempt + 1 < self.polls:
                await self.sleep(self.interval_s)
        raise VerificationError("the application is not running")


@final
@dataclass(frozen=True, slots=True)
class AppClosed:
    """`apps.close`: nothing still runs in any scope the close was asked of.

    A polite close lets an app ask first ("save changes?"), so the check waits a bounded time;
    an app still open after it is reported as not closed, never as closed.
    """

    opened: OpenedApps
    sleep: Sleep = asyncio.sleep
    polls: int = APP_CLOSE_POLLS
    interval_s: float = APP_START_POLL_S

    async def prepare(self, args: Args) -> PendingCheck:
        """See `Postcondition.prepare`; nothing is needed from before."""
        return _AfterOnly(self._check, args)

    async def _check(self, _args: Args, result: Result) -> None:
        units = result.get("units")
        if not isinstance(units, list) or not units or not all(isinstance(u, str) for u in units):
            raise VerificationError("the close named no scope to watch")
        for attempt in range(self.polls):
            still = [u for u in units if await asyncio.to_thread(self.opened.is_running, str(u))]
            if not still:
                return
            if attempt + 1 < self.polls:
                await self.sleep(self.interval_s)
        raise VerificationError("the application is still open")


def _programs(result: Result) -> frozenset[str]:
    raw = result.get("programs")
    if not isinstance(raw, list) or not raw or not all(isinstance(p, str) and p for p in raw):
        raise VerificationError("the launcher named no program to look for")
    return frozenset(str(program) for program in raw)


@final
@dataclass(frozen=True, slots=True)
class NoteWritten:
    """`notes.create`: the returned file exists and holds the note's body."""

    async def prepare(self, args: Args) -> PendingCheck:
        """See `Postcondition.prepare`; nothing is needed from before."""
        return _AfterOnly(self._check, args)

    @staticmethod
    async def _check(args: Args, result: Result) -> None:
        parsed: CreateNoteArgs | None = None
        with suppress(ValidationError):
            parsed = CreateNoteArgs.model_validate(args, strict=True)
        if parsed is None:
            raise VerificationError("the note request cannot be checked")
        path = _result_path(result, "path")
        written: str | None = None
        with suppress(OSError, UnicodeDecodeError):
            written = await asyncio.to_thread(_read_text, path)
        if written is None:
            raise VerificationError("the note file cannot be read")
        if parsed.body not in written:
            raise VerificationError("the note file does not hold the note")


@final
@dataclass(frozen=True, slots=True)
class NoteTrashed:
    """`notes.trash`: the note is gone from its path and present in the Trash."""

    async def prepare(self, args: Args) -> PendingCheck:
        """See `Postcondition.prepare`; nothing is needed from before."""
        return _AfterOnly(self._check, args)

    @staticmethod
    async def _check(_args: Args, result: Result) -> None:
        if await asyncio.to_thread(os.path.lexists, _result_path(result, "path")):
            raise VerificationError("the note is still there")
        if not await asyncio.to_thread(_result_path(result, "trashed").is_file):
            raise VerificationError("the note is not in the Trash")


def _read_text(path: Path) -> str:
    with path.open("rb") as note:
        return note.read(_NOTE_READ_LIMIT).decode("utf-8")


@final
@dataclass(frozen=True, slots=True)
class TextTyped:
    """`system.type_text`: the typer took every character (the screen is not read until Phase 6)."""

    async def prepare(self, args: Args) -> PendingCheck:
        """See `Postcondition.prepare`; nothing is needed from before."""
        return _AfterOnly(self._check, args)

    @staticmethod
    async def _check(args: Args, result: Result) -> None:
        expected: int | None = None
        with suppress(ExecutionError):
            expected = len(parse_type_text_args(args).text)
        if expected is None:
            raise VerificationError("the typing request cannot be checked")
        if result.get("chars") != expected:
            raise VerificationError("the typed text was not all typed")


def phase1_postconditions(
    *,
    home: Path,
    volume: VolumeControl,
    processes: ProcessProbe,
    opened: OpenedApps | None = None,
    sleep: Sleep = asyncio.sleep,
) -> dict[str, Postcondition]:
    """Return the postcondition of every shipped tool, bound to the same ports as its handler."""
    return {
        "files.create_folder": FolderCreated(),
        "files.remove_empty_folder": FolderRemoved(),
        "files.move": PathMoved(home),
        "system.set_volume": VolumeApplied(volume),
        "apps.open": AppRunning(processes, sleep=sleep),
        "apps.close": AppClosed(opened or NoOpenedApps(), sleep=sleep),
        "notes.create": NoteWritten(),
        "notes.trash": NoteTrashed(),
        "files.delete": PathHeld(home),
        "files.release": PathReleased(),
        "files.purge": PathPurged(),
        "system.type_text": TextTyped(),
    }
