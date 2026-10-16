"""The holding area keeps deleted paths whole until they are purged, and touches nothing else."""

from __future__ import annotations

from pathlib import Path

import pytest

from orvane.action.adapters import LocalHoldingArea


@pytest.fixture
def area(tmp_path: Path) -> LocalHoldingArea:
    return LocalHoldingArea(tmp_path / "data" / "outbox", protected=(tmp_path / "data",))


def test_a_held_file_keeps_its_identity_and_can_be_released(
    area: LocalHoldingArea, tmp_path: Path
) -> None:
    original = tmp_path / "home" / "a.txt"
    original.parent.mkdir()
    original.write_text("contents")
    inode = original.stat().st_ino

    held = area.hold(original)

    assert not original.exists()
    assert held.stat().st_ino == inode
    assert held.parent.parent == area.root
    assert (area.root.stat().st_mode & 0o777) == 0o700
    area.release(held, original)
    assert original.stat().st_ino == inode
    assert list(area.root.iterdir()) == []


def test_a_held_folder_is_purged_with_its_contents(area: LocalHoldingArea, tmp_path: Path) -> None:
    folder = tmp_path / "home" / "old"
    (folder / "deep").mkdir(parents=True)
    (folder / "deep" / "f.txt").write_text("x")

    held = area.hold(folder)
    area.purge(held)

    assert not folder.exists()
    assert list(area.root.iterdir()) == []


def test_a_symbolic_link_is_held_and_purged_as_itself(
    area: LocalHoldingArea, tmp_path: Path
) -> None:
    target = tmp_path / "home" / "target.txt"
    target.parent.mkdir()
    target.write_text("keep me")
    link = tmp_path / "home" / "link.txt"
    link.symlink_to(target)

    area.purge(area.hold(link))

    assert not link.is_symlink()
    assert target.read_text() == "keep me"


@pytest.mark.parametrize("protected", ["data", "data/ledger.db", "data/outbox", "."])
def test_protected_paths_and_their_ancestors_are_never_held(
    area: LocalHoldingArea, tmp_path: Path, protected: str
) -> None:
    (tmp_path / "data" / "outbox").mkdir(parents=True)
    (tmp_path / "data" / "ledger.db").write_text("ledger")

    with pytest.raises(PermissionError):
        area.hold(tmp_path / protected)

    assert (tmp_path / "data" / "ledger.db").read_text() == "ledger"


@pytest.mark.parametrize(
    "outside",
    [
        "home/a.txt",
        "data/ledger.db",
        "data/outbox",
        "data/outbox/slot/../../../home/a.txt",
        "data/outbox/slot/..",
    ],
)
def test_release_and_purge_never_touch_anything_outside_the_area(
    area: LocalHoldingArea, tmp_path: Path, outside: str
) -> None:
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "a.txt").write_text("keep")
    (tmp_path / "data" / "outbox").mkdir(parents=True)
    (tmp_path / "data" / "ledger.db").write_text("ledger")

    with pytest.raises(PermissionError):
        area.purge(tmp_path / outside)
    with pytest.raises(PermissionError):
        area.release(tmp_path / outside, tmp_path / "home" / "b.txt")

    assert (tmp_path / "home" / "a.txt").read_text() == "keep"
    assert (tmp_path / "data" / "ledger.db").read_text() == "ledger"


def test_release_never_overwrites_something_new_at_the_original_path(
    area: LocalHoldingArea, tmp_path: Path
) -> None:
    original = tmp_path / "home" / "a.txt"
    original.parent.mkdir()
    original.write_text("old")
    held = area.hold(original)
    original.write_text("new file the user made meanwhile")

    with pytest.raises(FileExistsError):
        area.release(held, original)

    assert original.read_text() == "new file the user made meanwhile"
    assert held.read_text() == "old"


def test_a_failed_hold_leaves_nothing_behind(area: LocalHoldingArea, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        area.hold(tmp_path / "home" / "missing.txt")

    assert not area.root.exists() or list(area.root.iterdir()) == []
