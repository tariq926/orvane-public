"""The daemon trashes notes into the freedesktop home Trash."""

from __future__ import annotations

from pathlib import Path

import pytest

from orvane_daemon.stack import home_trash_dir


def test_the_trash_follows_xdg_data_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))

    assert home_trash_dir(Path("/home/u")) == tmp_path / "data" / "Trash"


@pytest.mark.parametrize("value", [None, "", "relative/path"])
def test_without_a_usable_xdg_data_home_the_trash_is_under_home(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_DATA_HOME", value)

    assert home_trash_dir(Path("/home/u")) == Path("/home/u/.local/share/Trash")
