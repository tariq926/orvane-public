"""Apps Orvane opened: launched in their own systemd scope, listed from it, closed politely."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from orvane.action.opened_apps import UNIT_PREFIX, OpenedApp, SystemdOpenedApps, scoped


class _Run:
    """Answers each command from a table; records every argv it was given."""

    def __init__(self, answers: dict[str, tuple[int, str]]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(tuple(argv))
        for key, (code, out) in self.answers.items():
            if key in " ".join(argv):
                return subprocess.CompletedProcess(list(argv), code, out, "")
        return subprocess.CompletedProcess(list(argv), 0, "", "")


# Launching into a scope


def test_a_launch_runs_in_its_own_scope_named_for_the_app() -> None:
    unit, argv = scoped(
        "org.kde.kcalc",
        ("gtk-launch", "org.kde.kcalc"),
        systemd_run="/bin/systemd-run",
        token=lambda: "ab12",
    )

    assert unit == f"{UNIT_PREFIX}org.kde.kcalc-ab12.scope"
    assert argv == (
        "/bin/systemd-run",
        "--user",
        "--scope",
        f"--unit={UNIT_PREFIX}org.kde.kcalc-ab12",
        "--description=org.kde.kcalc",
        "--collect",
        "--quiet",
        "--",
        "gtk-launch",
        "org.kde.kcalc",
    )


def test_characters_a_unit_name_cannot_hold_are_replaced() -> None:
    unit, _ = scoped(
        "my app+x", ("gtk-launch", "x"), systemd_run="/bin/systemd-run", token=lambda: "1"
    )

    assert unit == f"{UNIT_PREFIX}my_app_x-1.scope"


def test_without_systemd_run_the_app_is_launched_as_before_and_cannot_be_closed() -> None:
    unit, argv = scoped("vlc", ("gtk-launch", "vlc"), systemd_run=None)

    assert unit is None
    assert argv == ("gtk-launch", "vlc")


# Which apps Orvane opened


def _listing(*units: tuple[str, str]) -> str:
    return json.dumps(
        [
            {"unit": unit, "description": description, "active": "active"}
            for unit, description in units
        ]
    )


def test_only_the_scopes_orvane_named_are_listed_as_opened_by_it(tmp_path: Path) -> None:
    run = _Run(
        {
            "list-units": (
                0,
                _listing(
                    (f"{UNIT_PREFIX}vlc-1.scope", "vlc"),
                    ("app-cursor-3712.scope", "app-cursor-3712.scope"),  # opened by the user
                    (f"{UNIT_PREFIX}bad-2.scope", "not an id!"),  # not a desktop id
                ),
            )
        }
    )

    opened = SystemdOpenedApps(run=run, cgroup_root=tmp_path).running()

    assert opened == (OpenedApp(app_id="vlc", unit=f"{UNIT_PREFIX}vlc-1.scope"),)


def test_no_systemd_listing_means_nothing_was_opened(tmp_path: Path) -> None:
    run = _Run({"list-units": (1, "")})

    assert SystemdOpenedApps(run=run, cgroup_root=tmp_path).running() == ()


def test_a_scope_is_running_while_systemd_says_it_is_active(tmp_path: Path) -> None:
    apps = SystemdOpenedApps(run=_Run({"is-active": (0, "active\n")}), cgroup_root=tmp_path)
    gone = SystemdOpenedApps(run=_Run({"is-active": (3, "inactive\n")}), cgroup_root=tmp_path)

    assert apps.is_running(f"{UNIT_PREFIX}vlc-1.scope")
    assert not gone.is_running(f"{UNIT_PREFIX}vlc-1.scope")


# Closing politely


def _cgroup(root: Path, *pids: int) -> str:
    group = "/user.slice/app.slice/app-orvane-vlc-1.scope"
    (root / group.lstrip("/")).mkdir(parents=True)
    (root / group.lstrip("/") / "cgroup.procs").write_text("".join(f"{pid}\n" for pid in pids))
    return group


def test_closing_asks_kwin_to_close_the_windows_of_the_scopes_processes(tmp_path: Path) -> None:
    group = _cgroup(tmp_path, 41, 42)
    scripts: list[str] = []

    class Run(_Run):
        def __call__(self, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
            if "org.kde.kwin.Scripting.loadScript" in argv:
                scripts.append(
                    Path(argv[argv.index("org.kde.kwin.Scripting.loadScript") + 1]).read_text()
                )
            return super().__call__(argv)

    run = Run({"ControlGroup": (0, f"{group}\n"), "loadScript": (0, "(7,)\n")})

    SystemdOpenedApps(run=run, cgroup_root=tmp_path).ask_to_close(f"{UNIT_PREFIX}vlc-1.scope")

    (script,) = scripts
    assert "[41, 42]" in script
    assert "closeWindow()" in script
    methods = [argv[argv.index("--method") + 1] for argv in run.calls if "--method" in argv]
    assert methods == [
        "org.kde.kwin.Scripting.loadScript",
        "org.kde.kwin.Script.run",
        "org.kde.kwin.Scripting.unloadScript",
    ]
    assert all("sh" not in argv[0] for argv in run.calls)  # never a shell


def test_kwin_refusing_the_script_is_an_error_and_the_script_is_unloaded(tmp_path: Path) -> None:
    group = _cgroup(tmp_path, 41)
    run = _Run({"ControlGroup": (0, f"{group}\n"), "loadScript": (0, "(-1,)\n")})

    with pytest.raises(OSError, match="KWin"):
        SystemdOpenedApps(run=run, cgroup_root=tmp_path).ask_to_close(f"{UNIT_PREFIX}vlc-1.scope")

    assert any("org.kde.kwin.Scripting.unloadScript" in argv for argv in run.calls)


def test_without_kwin_closing_is_an_error_not_a_kill(tmp_path: Path) -> None:
    group = _cgroup(tmp_path, 41)
    run = _Run({"ControlGroup": (0, f"{group}\n"), "loadScript": (1, "")})

    with pytest.raises(OSError):
        SystemdOpenedApps(run=run, cgroup_root=tmp_path).ask_to_close(f"{UNIT_PREFIX}vlc-1.scope")

    assert not any(word in " ".join(argv) for argv in run.calls for word in ("stop", "kill"))


@pytest.mark.parametrize(
    "unit", ["app-cursor-3712.scope", "../../etc", f"{UNIT_PREFIX}x/../y.scope"]
)
def test_only_orvanes_own_scopes_can_be_closed(tmp_path: Path, unit: str) -> None:
    run = _Run({})

    with pytest.raises(ValueError, match="Orvane"):
        SystemdOpenedApps(run=run, cgroup_root=tmp_path).ask_to_close(unit)

    assert run.calls == []


def test_a_control_group_outside_the_cgroup_tree_is_refused(tmp_path: Path) -> None:
    run = _Run({"ControlGroup": (0, "/../../etc\n")})

    with pytest.raises(OSError):
        SystemdOpenedApps(run=run, cgroup_root=tmp_path).ask_to_close(f"{UNIT_PREFIX}vlc-1.scope")


def test_a_scope_with_no_processes_left_needs_no_script(tmp_path: Path) -> None:
    group = _cgroup(tmp_path)
    run = _Run({"ControlGroup": (0, f"{group}\n")})

    SystemdOpenedApps(run=run, cgroup_root=tmp_path).ask_to_close(f"{UNIT_PREFIX}vlc-1.scope")

    assert not any("org.kde.kwin.Scripting.loadScript" in argv for argv in run.calls)
