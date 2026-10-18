"""Desktop app launch resolves planner-invented ids to real .desktop entries."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from fakes.actions import FakeFiles, FakeFolders, FakeHolding, FakeNotes, FakeVolume

from orvane.action.adapters import (
    DesktopAppLauncher,
    ProcProcessProbe,
    exec_programs,
    resolve_desktop_entry,
)
from orvane.action.builtins import BuiltinTools
from orvane.action.errors import ExecutionError
from orvane.action.ports import LaunchReceipt


def _desktop(tmp_path: Path, stem: str, name: str = "App", exec_line: str = "true") -> Path:
    path = tmp_path / f"{stem}.desktop"
    path.write_text(f"[Desktop Entry]\nType=Application\nName={name}\nExec={exec_line}\n")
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
    launcher = DesktopAppLauncher(tmp_path, systemd_run=None)
    with (
        patch("orvane.action.adapters.shutil.which", return_value="/usr/bin/gtk-launch"),
        patch("orvane.action.adapters.subprocess.run") as run,
    ):
        run.return_value = None
        receipt = launcher.launch("web_browser.firefox")
    run.assert_called_once()
    assert run.call_args.args[0] == ["gtk-launch", "firefox-esr"]
    assert receipt == LaunchReceipt(desktop_entry="firefox-esr", programs=frozenset({"true"}))


def test_a_launch_runs_in_its_own_scope_so_orvane_can_close_it_later(tmp_path: Path) -> None:
    _desktop(tmp_path, "vlc", "VLC media player", "vlc")
    launcher = DesktopAppLauncher(tmp_path, systemd_run="/usr/bin/systemd-run")
    with (
        patch("orvane.action.adapters.shutil.which", return_value="/usr/bin/gtk-launch"),
        patch("orvane.action.adapters.subprocess.run") as run,
    ):
        run.return_value = None
        receipt = launcher.launch("vlc")
    argv = run.call_args.args[0]
    assert argv[:3] == ["/usr/bin/systemd-run", "--user", "--scope"]
    assert argv[-3:] == ["--", "gtk-launch", "vlc"]
    assert receipt.unit is not None
    assert receipt.unit.startswith("app-orvane-vlc-")
    assert f"--unit={receipt.unit.removesuffix('.scope')}" in argv


def test_without_gtk_launch_the_desktop_file_is_opened_instead(tmp_path: Path) -> None:
    path = _desktop(tmp_path, "vlc", "VLC media player", "vlc")
    launcher = DesktopAppLauncher(tmp_path, systemd_run=None)
    with (
        patch("orvane.action.adapters.shutil.which", return_value=None),
        patch("orvane.action.adapters.subprocess.run") as run,
    ):
        run.return_value = None
        launcher.launch("vlc")
    assert run.call_args.args[0] == ["xdg-open", str(path)]


@pytest.mark.parametrize(
    ("exec_line", "programs"),
    [
        ("/usr/lib/firefox-esr/firefox-esr %u", {"firefox-esr"}),
        ("dolphin %u", {"dolphin"}),
        ("env GDK_BACKEND=x11 konsole --new-tab", {"konsole"}),
        ('"/opt/My App/app" --flag', {"app"}),
        ("flatpak run org.mozilla.firefox", set()),
        ("snap run code", set()),
        ("sh -c 'exec thing'", set()),
        ('unterminated "quote', set()),
        ("", set()),
    ],
)
def test_the_program_to_look_for_comes_from_exec(
    tmp_path: Path, exec_line: str, programs: set[str]
) -> None:
    desktop = _desktop(tmp_path, "app", exec_line=exec_line)

    assert exec_programs(desktop) == frozenset(programs)


def test_an_entry_without_exec_names_no_program(tmp_path: Path) -> None:
    path = tmp_path / "bare.desktop"
    path.write_text("[Desktop Entry]\nName=Bare\n")

    assert exec_programs(path) == frozenset()
    assert exec_programs(tmp_path / "missing.desktop") == frozenset()


def _process(root: Path, pid: int, comm: str, argv0: str) -> None:
    entry = root / str(pid)
    entry.mkdir()
    (entry / "comm").write_text(f"{comm}\n")
    (entry / "cmdline").write_bytes(argv0.encode() + b"\0--flag\0")


def test_the_process_probe_matches_by_name_or_first_argument(tmp_path: Path) -> None:
    _process(tmp_path, 10, "dolphin", "/usr/bin/dolphin")
    _process(tmp_path, 11, "MainThread", "/usr/lib/firefox-esr/firefox-esr")
    (tmp_path / "self").mkdir()  # non-pid entries are ignored
    probe = ProcProcessProbe(tmp_path)

    assert probe.running(frozenset({"dolphin"}))
    assert probe.running(frozenset({"firefox-esr"}))
    assert not probe.running(frozenset({"konsole"}))
    assert not probe.running(frozenset())


def test_the_process_probe_matches_kernel_truncated_names(tmp_path: Path) -> None:
    _process(tmp_path, 12, "plasma-systemmo", "")  # comm keeps 15 characters

    assert ProcProcessProbe(tmp_path).running(frozenset({"plasma-systemmonitor"}))


def test_processes_that_vanish_while_probing_are_skipped(tmp_path: Path) -> None:
    (tmp_path / "13").mkdir()  # exited between listing and reading: no comm, no cmdline
    _process(tmp_path, 14, "konsole", "konsole")

    assert ProcProcessProbe(tmp_path).running(frozenset({"konsole"}))


@pytest.mark.asyncio
async def test_apps_open_maps_launch_failure_to_execution_error(tmp_path: Path) -> None:
    class BoomApps:
        def launch(self, app_id: str) -> LaunchReceipt:
            raise FileNotFoundError(app_id)

    tools = BuiltinTools(
        FakeFolders(),
        FakeFiles(),
        FakeVolume(),
        BoomApps(),
        FakeNotes(tmp_path),
        home=tmp_path,
        holding=FakeHolding(tmp_path),
    )
    with pytest.raises(ExecutionError, match="could not open"):
        await tools.apps_open({"app_id": "web_browser.firefox"})


@pytest.mark.asyncio
async def test_apps_open_turns_a_name_into_the_app_id_it_launches(tmp_path: Path) -> None:
    launched: list[str] = []

    class RecordingApps:
        def launch(self, app_id: str) -> LaunchReceipt:
            launched.append(app_id)
            return LaunchReceipt(desktop_entry=app_id, programs=frozenset({"vlc"}))

    class Names:
        def app_id_for(self, name: str) -> str | None:
            return {"VLC media player": "vlc"}.get(name)

    tools = BuiltinTools(
        FakeFolders(),
        FakeFiles(),
        FakeVolume(),
        RecordingApps(),
        FakeNotes(tmp_path),
        home=tmp_path,
        holding=FakeHolding(tmp_path),
        app_names=Names(),
    )

    effect = await tools.apps_open({"app_id": "VLC media player"})

    assert launched == ["vlc"]
    assert effect.result == {
        "app_id": "VLC media player",
        "desktop_entry": "vlc",
        "programs": ["vlc"],
    }
