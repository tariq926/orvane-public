"""The holding area keeps deleted paths whole until they are purged, and touches nothing else."""

from __future__ import annotations

import os
from collections.abc import Callable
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


# A holding area per filesystem: a held path never crosses one


UID = os.getuid()
HOLD_DIR = f".orvane-outbox-{UID}"


def _devices(tmp_path: Path, *other: str) -> Callable[[Path], int]:
    """Pretend everything under each of `other` (relative to `tmp_path`) is another filesystem."""
    mounts = [tmp_path / name for name in other]

    def device(path: Path) -> int:
        for index, mount in enumerate(mounts, start=2):
            if path == mount or mount in path.parents:
                return index
        return 1

    return device


@pytest.fixture
def home(tmp_path: Path) -> Path:
    (tmp_path / "home" / "usb" / "photos").mkdir(parents=True)
    (tmp_path / "home" / "usb" / "photos" / "cat.jpg").write_text("cat")
    (tmp_path / "home" / "a.txt").write_text("a")
    return tmp_path / "home"


def _spanning(tmp_path: Path, home: Path, *other: str, uid: int = UID) -> LocalHoldingArea:
    return LocalHoldingArea(
        tmp_path / "data" / "outbox",
        protected=(tmp_path / "data",),
        home=home,
        device=_devices(tmp_path, *other),
        uid=uid,
    )


def test_a_file_on_another_filesystem_is_held_at_the_top_of_that_filesystem(
    tmp_path: Path, home: Path
) -> None:
    area = _spanning(tmp_path, home, "home/usb")
    photo = home / "usb" / "photos" / "cat.jpg"

    held = area.hold(photo)

    assert held.parent.parent == home / "usb" / HOLD_DIR
    assert (held.parent.parent.stat().st_mode & 0o777) == 0o700
    assert held.read_text() == "cat"
    area.release(held, photo)
    assert photo.read_text() == "cat"
    area.purge(area.hold(photo))
    assert not photo.exists()


def test_the_holding_folder_never_climbs_above_home(tmp_path: Path, home: Path) -> None:
    area = _spanning(tmp_path, home, "home")

    held = area.hold(home / "a.txt")

    assert held.parent.parent == home / HOLD_DIR


def test_a_file_on_the_data_filesystem_is_held_in_the_data_folder(
    tmp_path: Path, home: Path
) -> None:
    area = _spanning(tmp_path, home, "home/usb")

    assert area.hold(home / "a.txt").parent.parent == area.root


def test_a_planted_link_in_place_of_the_holding_folder_is_refused(
    tmp_path: Path, home: Path
) -> None:
    elsewhere = tmp_path / "attacker"
    elsewhere.mkdir()
    (home / "usb" / HOLD_DIR).symlink_to(elsewhere)
    area = _spanning(tmp_path, home, "home/usb")

    with pytest.raises(PermissionError):
        area.hold(home / "usb" / "photos" / "cat.jpg")

    assert (home / "usb" / "photos" / "cat.jpg").read_text() == "cat"
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize("mode", [0o755, 0o770, 0o701])
def test_a_holding_folder_others_can_reach_is_refused(
    tmp_path: Path, home: Path, mode: int
) -> None:
    (home / "usb" / HOLD_DIR).mkdir(mode=0o700)
    (home / "usb" / HOLD_DIR).chmod(mode)
    area = _spanning(tmp_path, home, "home/usb")

    with pytest.raises(PermissionError):
        area.hold(home / "usb" / "photos" / "cat.jpg")


def test_a_holding_folder_owned_by_someone_else_is_refused(tmp_path: Path, home: Path) -> None:
    (home / "usb" / f".orvane-outbox-{UID + 1}").mkdir(mode=0o700)
    area = _spanning(tmp_path, home, "home/usb", uid=UID + 1)

    with pytest.raises(PermissionError):
        area.hold(home / "usb" / "photos" / "cat.jpg")


def test_a_mount_point_itself_is_never_held(tmp_path: Path, home: Path) -> None:
    area = _spanning(tmp_path, home, "home/usb")

    with pytest.raises(PermissionError):
        area.hold(home / "usb")

    assert (home / "usb" / "photos" / "cat.jpg").exists()


def test_a_holding_folder_is_itself_protected(tmp_path: Path, home: Path) -> None:
    area = _spanning(tmp_path, home, "home/usb")
    area.hold(home / "usb" / "photos" / "cat.jpg")

    with pytest.raises(PermissionError):
        area.hold(home / "usb" / HOLD_DIR)


@pytest.mark.parametrize(
    "held",
    [
        "home/usb/.orvane-outbox-x/slot/cat.jpg",
        "home/usb/photos/slot/cat.jpg",
        "attacker/.orvane-outbox-{uid}/slot/cat.jpg",
    ],
)
def test_release_and_purge_accept_only_this_users_holding_folders_inside_home(
    tmp_path: Path, home: Path, held: str
) -> None:
    target = tmp_path / held.format(uid=UID)
    target.parent.mkdir(parents=True, mode=0o700)
    target.parent.parent.chmod(0o700)
    target.write_text("not held by Orvane")
    area = _spanning(tmp_path, home, "home/usb")

    with pytest.raises(PermissionError):
        area.purge(target)
    with pytest.raises(PermissionError):
        area.release(target, home / "b.txt")

    assert target.read_text() == "not held by Orvane"
