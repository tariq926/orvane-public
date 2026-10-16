"""Notes go to the freedesktop Trash, and nothing outside the notes folder ever does."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from orvane.action.adapters import FreedesktopTrash, LocalNotesStore

WHEN = datetime(2026, 10, 16, 9, 30, 5)  # noqa: DTZ001 - the Trash spec records local time


def _trash(tmp_path: Path) -> FreedesktopTrash:
    return FreedesktopTrash(tmp_path / "Trash", now=lambda: WHEN)


def _note(tmp_path: Path, name: str = "Groceries list.md") -> Path:
    path = tmp_path / "Notes" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Groceries\n\nmilk\n", encoding="utf-8")
    return path


def test_a_trashed_file_is_moved_with_its_trashinfo(tmp_path: Path) -> None:
    note = _note(tmp_path)

    trashed = _trash(tmp_path).put(note)

    assert trashed == tmp_path / "Trash" / "files" / "Groceries list.md"
    assert trashed.read_text(encoding="utf-8").endswith("milk\n")
    assert not note.exists()
    info = (tmp_path / "Trash" / "info" / "Groceries list.md.trashinfo").read_text()
    assert info == (
        "[Trash Info]\n"
        f"Path={tmp_path.as_posix().replace(' ', '%20')}/Notes/Groceries%20list.md\n"
        "DeletionDate=2026-10-16T09:30:05\n"
    )


def test_a_name_already_in_the_trash_gets_a_new_one(tmp_path: Path) -> None:
    trash = _trash(tmp_path)
    first = trash.put(_note(tmp_path))
    second = trash.put(_note(tmp_path))

    assert first.name == "Groceries list.md"
    assert second.name == "Groceries list.2.md"
    assert (tmp_path / "Trash" / "info" / "Groceries list.2.md.trashinfo").is_file()


def test_a_file_that_cannot_be_moved_leaves_no_trashinfo_behind(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        _trash(tmp_path).put(tmp_path / "Notes" / "missing.md")

    assert list((tmp_path / "Trash" / "info").iterdir()) == []


def test_the_trash_folders_are_private(tmp_path: Path) -> None:
    _trash(tmp_path).put(_note(tmp_path))

    for folder in ("", "files", "info"):
        assert ((tmp_path / "Trash" / folder).stat().st_mode & 0o777) == 0o700


def test_a_note_is_discarded_into_the_trash(tmp_path: Path) -> None:
    store = LocalNotesStore(tmp_path / "Notes", trash=_trash(tmp_path))
    note = _note(tmp_path)

    assert store.discard(note) == tmp_path / "Trash" / "files" / note.name
    assert not note.exists()


@pytest.mark.parametrize("outside", ["../secret.txt", "/etc/hostname"])
def test_a_path_outside_the_notes_folder_is_never_discarded(tmp_path: Path, outside: str) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("keep me")
    store = LocalNotesStore(tmp_path / "Notes", trash=_trash(tmp_path))
    _note(tmp_path)

    with pytest.raises(PermissionError):
        store.discard(tmp_path / "Notes" / outside)

    assert secret.read_text() == "keep me"


def test_a_symlink_in_the_notes_folder_cannot_reach_outside_it(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("keep me")
    _note(tmp_path)
    link = tmp_path / "Notes" / "link.md"
    link.symlink_to(secret)
    store = LocalNotesStore(tmp_path / "Notes", trash=_trash(tmp_path))

    with pytest.raises(PermissionError):
        store.discard(link)

    assert secret.read_text() == "keep me"


def test_a_folder_in_the_notes_folder_is_not_discarded(tmp_path: Path) -> None:
    _note(tmp_path)
    (tmp_path / "Notes" / "sub").mkdir()
    store = LocalNotesStore(tmp_path / "Notes", trash=_trash(tmp_path))

    with pytest.raises(PermissionError):
        store.discard(tmp_path / "Notes" / "sub")
