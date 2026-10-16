"""Desktop app launch resolves planner-invented ids to real .desktop entries."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from orvane.action.adapters import DesktopAppLauncher, resolve_desktop_entry
from orvane.action.builtins import BuiltinTools
from orvane.action.errors import ExecutionError
from tests.unit.action.test_tools import FakeFiles, FakeFolders, FakeNotes, FakeVolume


def _desktop(tmp_path: Path, stem: str, name: str = "App") -> Path:
    path = tmp_path / f"{stem}.desktop"
    path.write_text(f"[Desktop Entry]\nType=Application\nName={name}\nExec=true\n")
    return path


def test_resolve_exact_stem(tmp_path: Path) -> None:
    expected = _desktop(tmp_path, "firefox-esr", "Firefox ESR")
    assert resolve_desktop_entry("firefox-esr", primary=tmp_path) == expected


def test_resolve_dotted_planner_id_to_firefox(tmp_path: Path) -> None:
    expected = _desktop(tmp_path, "firefox", "Firefox")
    assert resolve_desktop_entry("web_browser.firefox", primary=tmp_path) == expected


def test_resolve_prefers_shorter_firefox_stem(tmp_path: Path) -> None:
    _desktop(tmp_path, "firefox-selector", "Selector")
    expected = _desktop(tmp_path, "firefox", "Firefox")
    assert resolve_desktop_entry("web_browser.firefox", primary=tmp_path) == expected


def test_resolve_unknown_returns_none(tmp_path: Path) -> None:
    assert resolve_desktop_entry("no.such.app", primary=tmp_path) is None


def test_launch_raises_file_not_found_for_unknown(tmp_path: Path) -> None:
    launcher = DesktopAppLauncher(tmp_path)
    with pytest.raises(FileNotFoundError):
        launcher.launch("web_browser.missing")


def test_launch_uses_gtk_launch_with_resolved_stem(tmp_path: Path) -> None:
    _desktop(tmp_path, "firefox-esr")
    launcher = DesktopAppLauncher(tmp_path)
    with patch("orvane.action.adapters.subprocess.run") as run:
        run.return_value = None
        launcher.launch("web_browser.firefox")
    run.assert_called_once()
    assert run.call_args.args[0] == ["gtk-launch", "firefox-esr"]


@pytest.mark.asyncio
async def test_apps_open_maps_launch_failure_to_execution_error(tmp_path: Path) -> None:
    class BoomApps:
        def launch(self, app_id: str) -> None:
            raise FileNotFoundError(app_id)

    tools = BuiltinTools(
        FakeFolders(),
        FakeFiles(),
        FakeVolume(),
        BoomApps(),
        FakeNotes(),
        home=tmp_path,
    )
    with pytest.raises(ExecutionError, match="could not open"):
        await tools.apps_open({"app_id": "web_browser.firefox"})
