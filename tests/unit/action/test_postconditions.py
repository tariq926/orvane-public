"""Postconditions: each Phase 1 tool's check holds on the real effect and fails without it."""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes.actions import FakeProcesses, FakeVolume, no_wait

from orvane.action.errors import ExecutionError, VerificationError
from orvane.action.postconditions import (
    APP_START_POLLS,
    AppRunning,
    FolderCreated,
    FolderRemoved,
    NoteTrashed,
    NoteWritten,
    PathMoved,
    TextTyped,
    VolumeApplied,
)
from orvane.action.types import Args

# files.create_folder and files.remove_empty_folder


async def test_a_created_folder_is_confirmed(tmp_path: Path) -> None:
    (tmp_path / "made").mkdir()
    check = await FolderCreated().prepare({"path": "made"})

    await check.confirm({"path": str(tmp_path / "made")})


@pytest.mark.parametrize("result", [{"path": "/nonexistent/orvane"}, {}, {"path": 7}])
async def test_a_folder_that_is_not_there_is_not_confirmed(result: dict[str, object]) -> None:
    check = await FolderCreated().prepare({"path": "x"})

    with pytest.raises(VerificationError):
        await check.confirm(result)


async def test_a_file_where_the_folder_should_be_is_not_confirmed(tmp_path: Path) -> None:
    (tmp_path / "made").write_text("not a folder")
    check = await FolderCreated().prepare({"path": "made"})

    with pytest.raises(VerificationError):
        await check.confirm({"path": str(tmp_path / "made")})


async def test_a_removed_folder_is_confirmed_only_once_it_is_gone(tmp_path: Path) -> None:
    check = await FolderRemoved().prepare({"path": "gone"})
    await check.confirm({"path": str(tmp_path / "gone")})

    (tmp_path / "still").mkdir()
    with pytest.raises(VerificationError):
        await check.confirm({"path": str(tmp_path / "still")})


# files.move


async def test_a_move_is_confirmed_when_the_same_file_is_at_the_destination(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.txt").write_text("contents")
    check = await PathMoved(tmp_path).prepare({"source": "a.txt", "destination": "b.txt"})
    (tmp_path / "a.txt").rename(tmp_path / "b.txt")

    await check.confirm({"source": str(tmp_path / "a.txt"), "destination": str(tmp_path / "b.txt")})


async def test_a_moved_folder_is_confirmed_without_reading_its_contents(tmp_path: Path) -> None:
    (tmp_path / "dir").mkdir()
    (tmp_path / "dir" / "big.bin").write_bytes(b"\0" * 1024)
    check = await PathMoved(tmp_path).prepare({"source": "dir", "destination": "moved"})
    (tmp_path / "dir").rename(tmp_path / "moved")

    await check.confirm({"source": str(tmp_path / "dir"), "destination": str(tmp_path / "moved")})


async def test_a_move_that_left_the_source_behind_is_not_confirmed(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("contents")
    (tmp_path / "b.txt").write_text("contents")
    check = await PathMoved(tmp_path).prepare({"source": "a.txt", "destination": "b.txt"})

    with pytest.raises(VerificationError):
        await check.confirm(
            {"source": str(tmp_path / "a.txt"), "destination": str(tmp_path / "b.txt")}
        )


async def test_a_different_file_at_the_destination_is_not_confirmed(tmp_path: Path) -> None:
    # Same name and same bytes, but not the object that was moved: something else put it there.
    (tmp_path / "a.txt").write_text("contents")
    check = await PathMoved(tmp_path).prepare({"source": "a.txt", "destination": "b.txt"})
    (tmp_path / "b.txt").write_bytes((tmp_path / "a.txt").read_bytes())
    (tmp_path / "a.txt").unlink()

    with pytest.raises(VerificationError):
        await check.confirm(
            {"source": str(tmp_path / "a.txt"), "destination": str(tmp_path / "b.txt")}
        )


async def test_a_missing_source_cannot_later_be_confirmed_as_moved(tmp_path: Path) -> None:
    check = await PathMoved(tmp_path).prepare({"source": "nope", "destination": "b.txt"})
    (tmp_path / "b.txt").write_text("appeared")

    with pytest.raises(VerificationError):
        await check.confirm(
            {"source": str(tmp_path / "nope"), "destination": str(tmp_path / "b.txt")}
        )


async def test_a_move_outside_home_is_refused_before_anything_happens(tmp_path: Path) -> None:
    with pytest.raises(ExecutionError):
        await PathMoved(tmp_path).prepare({"source": "/etc/passwd", "destination": "x"})


# system.set_volume


@pytest.mark.parametrize(
    ("args", "result"),
    [
        ({"level": 40}, {"level": 40, "previous": 50}),
        ({"delta": -10}, {"level": 40, "previous": 50}),
    ],
)
async def test_a_volume_level_is_confirmed_by_reading_it_back(
    args: Args, result: dict[str, object]
) -> None:
    volume = FakeVolume(level=40)
    check = await VolumeApplied(volume).prepare(args)

    await check.confirm(result)


@pytest.mark.parametrize("args", [{"level": 40}, {"delta": -10}])
async def test_a_volume_that_did_not_change_is_not_confirmed(args: Args) -> None:
    volume = FakeVolume(level=50)
    check = await VolumeApplied(volume).prepare(args)

    with pytest.raises(VerificationError):
        await check.confirm({"level": 40, "previous": 50})


async def test_mute_and_unmute_are_confirmed_by_the_mute_state() -> None:
    volume = FakeVolume(muted=True)
    await (await VolumeApplied(volume).prepare({"muted": True})).confirm({"muted": True})
    with pytest.raises(VerificationError):
        await (await VolumeApplied(volume).prepare({"muted": False})).confirm({"muted": False})


# apps.open


async def test_an_app_is_confirmed_once_its_program_is_running() -> None:
    processes = FakeProcesses(running_programs={"firefox-esr"})
    check = await AppRunning(processes, sleep=no_wait).prepare({"app_id": "firefox-esr"})

    await check.confirm({"app_id": "firefox-esr", "programs": ["firefox-esr"]})


async def test_an_app_that_never_starts_is_not_confirmed_after_bounded_polling() -> None:
    processes = FakeProcesses()
    check = await AppRunning(processes, sleep=no_wait).prepare({"app_id": "firefox-esr"})

    with pytest.raises(VerificationError):
        await check.confirm({"app_id": "firefox-esr", "programs": ["firefox-esr"]})

    assert processes.probes == APP_START_POLLS


async def test_an_app_that_starts_while_polling_is_confirmed() -> None:
    processes = FakeProcesses()

    async def start_on_first_wait(_seconds: float) -> None:
        processes.running_programs.add("dolphin")

    check = await AppRunning(processes, sleep=start_on_first_wait).prepare({"app_id": "dolphin"})

    await check.confirm({"app_id": "dolphin", "programs": ["dolphin"]})
    assert processes.probes == 2


@pytest.mark.parametrize("programs", [[], None, [3]])
async def test_an_app_whose_program_is_unknown_is_not_confirmed(programs: object) -> None:
    processes = FakeProcesses(running_programs={"anything"})
    check = await AppRunning(processes, sleep=no_wait).prepare({"app_id": "org.flatpak.App"})

    with pytest.raises(VerificationError):
        await check.confirm({"app_id": "org.flatpak.App", "programs": programs})


# notes.create and system.type_text


async def test_a_note_is_confirmed_when_its_file_holds_the_body(tmp_path: Path) -> None:
    note = tmp_path / "n.md"
    note.write_text("# Title\n\nbuy milk\n", encoding="utf-8")
    check = await NoteWritten().prepare({"title": "Title", "body": "buy milk"})

    await check.confirm({"path": str(note), "title": "Title"})


async def test_a_missing_or_wrong_note_is_not_confirmed(tmp_path: Path) -> None:
    check = await NoteWritten().prepare({"title": "Title", "body": "buy milk"})
    with pytest.raises(VerificationError):
        await check.confirm({"path": str(tmp_path / "missing.md")})

    (tmp_path / "other.md").write_text("# Title\n\nsomething else\n", encoding="utf-8")
    with pytest.raises(VerificationError):
        await check.confirm({"path": str(tmp_path / "other.md")})


async def test_typed_text_is_confirmed_only_with_the_count_that_was_asked_for() -> None:
    check = await TextTyped().prepare({"text": "hello"})
    await check.confirm({"chars": 5})

    with pytest.raises(VerificationError):
        await check.confirm({"chars": 0})


# Requests that cannot be checked are never confirmed


@pytest.mark.parametrize(
    ("postcondition", "args", "result"),
    [
        (VolumeApplied(FakeVolume()), {"level": 400}, {"level": 400}),
        (VolumeApplied(FakeVolume(level=40)), {"level": 40}, {"level": True}),
        (NoteWritten(), {"title": "t"}, {"path": "/nonexistent/x.md"}),
        (TextTyped(), {"text": 5}, {"chars": 5}),
    ],
)
async def test_a_request_or_result_that_cannot_be_checked_is_not_confirmed(
    postcondition: VolumeApplied | NoteWritten | TextTyped, args: Args, result: dict[str, object]
) -> None:
    check = await postcondition.prepare(args)

    with pytest.raises(VerificationError):
        await check.confirm(result)


async def test_a_move_with_invalid_arguments_is_refused_before_anything_happens(
    tmp_path: Path,
) -> None:
    with pytest.raises(ExecutionError) as caught:
        await PathMoved(tmp_path).prepare({"source": 3, "destination": "x"})

    assert caught.value.__context__ is None


async def test_a_trashed_note_is_confirmed_only_when_it_moved_into_the_trash(
    tmp_path: Path,
) -> None:
    (tmp_path / "Trash").mkdir()
    (tmp_path / "Trash" / "n.md").write_text("note")
    check = await NoteTrashed().prepare({"path": str(tmp_path / "n.md")})
    await check.confirm({"path": str(tmp_path / "n.md"), "trashed": str(tmp_path / "Trash/n.md")})

    (tmp_path / "n.md").write_text("still here")
    with pytest.raises(VerificationError, match="still there"):
        await check.confirm(
            {"path": str(tmp_path / "n.md"), "trashed": str(tmp_path / "Trash/n.md")}
        )
    (tmp_path / "n.md").unlink()
    with pytest.raises(VerificationError, match="not in the Trash"):
        await check.confirm(
            {"path": str(tmp_path / "n.md"), "trashed": str(tmp_path / "Trash/missing.md")}
        )
