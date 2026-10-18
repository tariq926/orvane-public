"""The apps Orvane opened: each launched in its own systemd scope, so it can be closed later.

`scoped` wraps a launch in `systemd-run --user --scope --unit=app-orvane-<id>-<random>`, the
`app-<launcher>-<id>-<random>.scope` naming systemd's desktop integration uses. The app's processes
then live in that scope's control group, so systemd itself is the record of what Orvane opened:
it survives a daemon restart and needs no state of Orvane's own. An app that hands the request to
a copy already running (a second Firefox window) leaves its scope at once; Orvane did not open
that copy, so it is never listed or closed.

Closing is polite: a KWin script asks the windows of the scope's processes to close, as their
close button does, so an app with unsaved work can ask first. There is no forced fallback: on a
desktop without KWin scripting, closing fails and nothing is closed. Every command is an argument
vector, never a shell; the script holds only process ids.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess  # nosec B404 - fixed argv to systemctl, systemd-run and gdbus; never a shell
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, final

from orvane.action.ports import OpenedApp

UNIT_PREFIX: Final = "app-orvane-"
COMMAND_TIMEOUT_S: Final = 5.0
_UNIT: Final = re.compile(rf"{UNIT_PREFIX}[A-Za-z0-9_.-]+\.scope")
_APP_ID: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
_UNSAFE_IN_UNIT: Final = re.compile(r"[^A-Za-z0-9_.-]")
_SCRIPT_ID: Final = re.compile(r"\((-?\d+),?\)")
_KWIN: Final = ("gdbus", "call", "--session", "--dest", "org.kde.KWin")

Run = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]

__all__ = ["UNIT_PREFIX", "OpenedApp", "SystemdOpenedApps", "scoped"]


def scoped(
    app_id: str,
    argv: Sequence[str],
    *,
    systemd_run: str | None,
    token: Callable[[], str] = lambda: secrets.token_hex(4),
) -> tuple[str | None, tuple[str, ...]]:
    """`argv` run in its own scope named for `app_id`, and the scope's unit name.

    Without `systemd_run` (its path), `argv` is returned as it is, with no unit: the app opens,
    but Orvane cannot later tell that it opened it.
    """
    if systemd_run is None:
        return None, tuple(argv)
    name = f"{UNIT_PREFIX}{_UNSAFE_IN_UNIT.sub('_', app_id)}-{token()}"
    wrapped = (
        systemd_run,
        "--user",
        "--scope",
        f"--unit={name}",
        f"--description={app_id}",
        "--collect",
        "--quiet",
        "--",
        *argv,
    )
    return f"{name}.scope", wrapped


def _run(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 - an argument vector of fixed programs, never a shell
        list(argv), capture_output=True, text=True, timeout=COMMAND_TIMEOUT_S, check=False
    )


@final
@dataclass(frozen=True, slots=True)
class SystemdOpenedApps:
    """`OpenedApps` from the user's systemd manager and KDE's window manager."""

    run: Run = field(default=_run)
    cgroup_root: Path = Path("/sys/fs/cgroup")

    def running(self) -> tuple[OpenedApp, ...]:
        """See `OpenedApps.running`: the active scopes Orvane named, by the app they hold."""
        listed = self.run(
            (
                "systemctl",
                "--user",
                "list-units",
                "--type=scope",
                "--state=active",
                "--plain",
                "--no-legend",
                "--output=json",
                f"{UNIT_PREFIX}*",
            )
        )
        if listed.returncode != 0:
            return ()
        try:
            rows = json.loads(listed.stdout or "[]")
        except ValueError:
            return ()
        opened: list[OpenedApp] = []
        for row in rows if isinstance(rows, list) else []:
            unit = row.get("unit") if isinstance(row, dict) else None
            app_id = row.get("description") if isinstance(row, dict) else None
            if (
                isinstance(unit, str)
                and isinstance(app_id, str)
                and _UNIT.fullmatch(unit)
                and _APP_ID.fullmatch(app_id)
            ):
                opened.append(OpenedApp(app_id=app_id, unit=unit))
        return tuple(opened)

    def is_running(self, unit: str) -> bool:
        """See `OpenedApps.is_running`."""
        _own(unit)
        return self.run(("systemctl", "--user", "is-active", "--quiet", unit)).returncode == 0

    def ask_to_close(self, unit: str) -> None:
        """See `OpenedApps.ask_to_close`."""
        _own(unit)
        pids = self._processes(unit)
        if not pids:
            return
        script = (
            f"const pids = {json.dumps(pids)};\n"
            "for (const window of workspace.windowList()) {\n"
            "    if (pids.includes(window.pid) && window.closeable) { window.closeWindow(); }\n"
            "}\n"
        )
        plugin = f"orvane-close-{secrets.token_hex(4)}"
        with tempfile.TemporaryDirectory(prefix="orvane-close-") as folder:
            path = Path(folder) / f"{plugin}.js"
            path.write_text(script, encoding="utf-8")
            try:
                self._run_script(path, plugin)
            finally:
                self.run(
                    (
                        *_KWIN,
                        "--object-path",
                        "/Scripting",
                        "--method",
                        "org.kde.kwin.Scripting.unloadScript",
                        plugin,
                    )
                )

    def _run_script(self, path: Path, plugin: str) -> None:
        loaded = self.run(
            (
                *_KWIN,
                "--object-path",
                "/Scripting",
                "--method",
                "org.kde.kwin.Scripting.loadScript",
                str(path),
                plugin,
            )
        )
        found = _SCRIPT_ID.search(loaded.stdout or "") if loaded.returncode == 0 else None
        if found is None or int(found.group(1)) < 0:
            raise OSError("KWin did not load the close script")
        started = self.run(
            (
                *_KWIN,
                "--object-path",
                f"/Scripting/Script{found.group(1)}",
                "--method",
                "org.kde.kwin.Script.run",
            )
        )
        if started.returncode != 0:
            raise OSError("KWin did not run the close script")

    def _processes(self, unit: str) -> list[int]:
        shown = self.run(("systemctl", "--user", "show", unit, "-p", "ControlGroup", "--value"))
        group = (shown.stdout or "").strip()
        if shown.returncode != 0 or not group:
            return []
        procs = (self.cgroup_root / group.lstrip("/")).resolve() / "cgroup.procs"
        if not procs.is_relative_to(self.cgroup_root.resolve()):
            raise OSError("the scope's control group is outside the cgroup tree")
        try:
            lines = procs.read_text(encoding="ascii").split()
        except OSError:
            return []
        return [int(line) for line in lines if line.isdigit()]


def _own(unit: str) -> None:
    if not _UNIT.fullmatch(unit) or ".." in unit:
        raise ValueError("that is not a scope Orvane opened")
