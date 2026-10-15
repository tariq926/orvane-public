"""Postcondition checks after a tool runs (U5, Phase 1 subset)."""

from __future__ import annotations

from pathlib import Path

from orvane.action.errors import VerificationError
from orvane.action.ports import VolumeControl
from orvane.action.types import Args


def verify(tool_id: str, args: Args, result: dict[str, object], *, volume: VolumeControl) -> None:
    """Raise if the postcondition for `tool_id` is not met.

    Raises:
        VerificationError: If verification fails.
    """
    if tool_id == "files.create_folder":
        _verify_folder_created(result)
        return
    if tool_id == "files.move":
        _verify_move(result)
        return
    if tool_id == "system.set_volume":
        _verify_volume(args, volume)
        return
    if tool_id == "files.remove_empty_folder":
        _verify_folder_removed(result)
        return
    if tool_id == "system.type_text":
        chars = result.get("chars")
        if not isinstance(chars, int) or chars < 1:
            raise VerificationError("typed text length was not recorded")
        return
    if tool_id in ("apps.open", "notes.create"):
        return


def _verify_folder_created(result: dict[str, object]) -> None:
    path = result.get("path")
    if not isinstance(path, str) or not Path(path).is_dir():
        raise VerificationError("folder was not created")


def _verify_move(result: dict[str, object]) -> None:
    destination = result.get("destination")
    if not isinstance(destination, str) or not Path(destination).exists():
        raise VerificationError("destination does not exist after move")


def _verify_folder_removed(result: dict[str, object]) -> None:
    path = result.get("path")
    if not isinstance(path, str) or Path(path).exists():
        raise VerificationError("folder was not removed")


def _verify_volume(args: Args, volume: VolumeControl) -> None:
    muted = args.get("muted")
    if muted is True:
        if not volume.is_muted():
            raise VerificationError("output is not muted")
        return
    if muted is False:
        if volume.is_muted():
            raise VerificationError("output is still muted")
        return
    level = args.get("level")
    if isinstance(level, int):
        if volume.get_percent() != level:
            raise VerificationError("volume does not match the requested level")
        return
    if args.get("delta") is not None:
        return
    raise VerificationError("invalid volume arguments")
