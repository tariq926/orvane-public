"""`apps.close`: only an app Orvane opened is closed, politely, and the close is then checked."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from fakes.actions import FakeFiles, FakeFolders, FakeHolding, FakeNotes, FakeVolume

from orvane.action.builtins import BuiltinTools
from orvane.action.errors import (
    CloseUnavailableError,
    NotOpenedByOrvaneError,
    VerificationError,
)
from orvane.action.opened_apps import OpenedApp
from orvane.action.ports import LaunchReceipt
from orvane.action.postconditions import AppClosed

VLC_1 = OpenedApp(app_id="vlc", unit="app-orvane-vlc-1.scope")
VLC_2 = OpenedApp(app_id="vlc", unit="app-orvane-vlc-2.scope")
KCALC = OpenedApp(app_id="org.kde.kcalc", unit="app-orvane-org.kde.kcalc-3.scope")


class _Opened:
    def __init__(self, *apps: OpenedApp, refuse: bool = False) -> None:
        self.apps = list(apps)
        self.asked: list[str] = []
        self.refuse = refuse

    def running(self) -> tuple[OpenedApp, ...]:
        return tuple(self.apps)

    def ask_to_close(self, unit: str) -> None:
        if self.refuse:
            raise OSError("KWin did not load the script")
        self.asked.append(unit)

    def is_running(self, unit: str) -> bool:
        return any(app.unit == unit for app in self.apps)


class _Names:
    def app_id_for(self, name: str) -> str | None:
        return {"VLC": "vlc", "calculator": "org.kde.kcalc"}.get(name)


class _NoApps:
    def launch(self, app_id: str) -> LaunchReceipt:
        raise AssertionError("closing never launches")


def _tools(tmp_path: Path, opened: _Opened) -> BuiltinTools:
    return BuiltinTools(
        FakeFolders(),
        FakeFiles(),
        FakeVolume(),
        _NoApps(),
        FakeNotes(tmp_path),
        home=tmp_path,
        holding=FakeHolding(tmp_path),
        app_names=_Names(),
        opened=opened,
    )


async def test_every_window_orvane_opened_for_that_app_is_asked_to_close(tmp_path: Path) -> None:
    opened = _Opened(VLC_1, KCALC, VLC_2)

    effect = await _tools(tmp_path, opened).apps_close({"app_id": "VLC"})

    assert opened.asked == [VLC_1.unit, VLC_2.unit]
    assert effect.result == {
        "app_id": "VLC",
        "desktop_entry": "vlc",
        "units": [VLC_1.unit, VLC_2.unit],
    }


async def test_an_app_orvane_did_not_open_is_never_closed(tmp_path: Path) -> None:
    opened = _Opened(KCALC)

    with pytest.raises(NotOpenedByOrvaneError):
        await _tools(tmp_path, opened).apps_close({"app_id": "VLC"})

    assert opened.asked == []


async def test_a_desktop_that_cannot_close_politely_closes_nothing(tmp_path: Path) -> None:
    opened = _Opened(VLC_1, refuse=True)

    with pytest.raises(CloseUnavailableError):
        await _tools(tmp_path, opened).apps_close({"app_id": "VLC"})


async def test_the_close_is_confirmed_once_every_scope_has_ended() -> None:
    opened = _Opened()  # nothing left running
    pending = await AppClosed(opened, sleep=_no_sleep).prepare({"app_id": "VLC"})

    await pending.confirm({"units": [VLC_1.unit]})


async def test_an_app_still_open_after_the_wait_is_not_reported_closed() -> None:
    opened = _Opened(VLC_1)  # it is asking "save changes?"
    pending = await AppClosed(opened, sleep=_no_sleep, polls=3).prepare({"app_id": "VLC"})

    with pytest.raises(VerificationError, match="still open"):
        await pending.confirm({"units": [VLC_1.unit]})


async def _no_sleep(_seconds: float) -> None:
    return None


FIREFOX = OpenedApp(app_id="firefox-esr", unit="app-orvane-firefox-esr-4.scope")


class _NoNames:
    def app_id_for(self, name: str) -> str | None:
        return None


async def test_an_app_orvane_opened_is_found_by_the_words_of_its_id(tmp_path: Path) -> None:
    opened = _Opened(FIREFOX, KCALC)
    tools = _tools(tmp_path, opened)
    tools = replace(tools, app_names=_NoNames())

    effect = await tools.apps_close({"app_id": "firefox"})

    assert opened.asked == [FIREFOX.unit]
    assert effect.result["desktop_entry"] == "firefox-esr"


async def test_words_that_fit_two_opened_apps_close_neither(tmp_path: Path) -> None:
    other = OpenedApp(app_id="firefox-developer", unit="app-orvane-firefox-developer-5.scope")
    opened = _Opened(FIREFOX, other)
    tools = replace(_tools(tmp_path, opened), app_names=_NoNames())

    with pytest.raises(NotOpenedByOrvaneError):
        await tools.apps_close({"app_id": "firefox"})
    assert opened.asked == []
