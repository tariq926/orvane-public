"""Closing apps end to end: only what Orvane opened, after asking, and the planner knows them."""

from __future__ import annotations

import json
from pathlib import Path

from fakes.daemon import open_daemon_services
from fakes.scripted_backend import SequencedBackend

from orvane.action.ports import OpenedApp
from orvane.cognition.backend import StreamChunk
from orvane.glassbox.approvals import Approver
from orvane_daemon.utterance import Denied, NeedsApproval, handle_utterance

REASONER = "qwen3:4b"


class _Systemd:
    """Stands in for the user's systemd: the scopes Orvane opened, and closing them."""

    def __init__(self, *apps: OpenedApp) -> None:
        self.apps = list(apps)
        self.closed: list[str] = []

    def running(self) -> tuple[OpenedApp, ...]:
        return tuple(self.apps)

    def ask_to_close(self, unit: str, /) -> None:
        self.closed.append(unit)
        self.apps = [app for app in self.apps if app.unit != unit]

    def is_running(self, unit: str, /) -> bool:
        return any(app.unit == unit for app in self.apps)


def _installed(root: Path) -> None:
    applications = root / "applications"
    applications.mkdir(parents=True, exist_ok=True)
    for stem, name in (("vlc", "VLC media player"), ("firefox", "Firefox Web Browser")):
        (applications / f"{stem}.desktop").write_text(
            f"[Desktop Entry]\nType=Application\nName={name}\nExec={stem}\n"
        )


VLC = OpenedApp(app_id="vlc", unit="app-orvane-vlc-1.scope")


async def test_an_app_orvane_opened_is_closed_after_the_user_approves(tmp_path: Path) -> None:
    systemd = _Systemd(VLC)
    daemon = open_daemon_services(tmp_path, opened_apps=systemd)
    _installed(tmp_path)
    daemon.services.app_catalog.refresh()
    try:
        asked = await handle_utterance(daemon.services, "close vlc", principal="user:local")
        assert isinstance(asked, NeedsApproval)
        assert asked.card.tool == "apps.close"
        assert systemd.closed == []

        await daemon.services.gateway.approve(
            asked.card.approval, approver=Approver.TYPED, principal="user:local"
        )
    finally:
        daemon.close()

    assert systemd.closed == [VLC.unit]


async def test_an_app_the_user_opened_is_refused_before_any_approval(tmp_path: Path) -> None:
    systemd = _Systemd(VLC)
    daemon = open_daemon_services(tmp_path, opened_apps=systemd)
    _installed(tmp_path)
    daemon.services.app_catalog.refresh()
    try:
        outcome = await handle_utterance(daemon.services, "close firefox", principal="user:local")
    finally:
        daemon.close()

    assert outcome == Denied("NotOpenedByOrvaneError")
    assert systemd.closed == []


async def test_the_planner_is_told_which_apps_orvane_opened(tmp_path: Path) -> None:
    model = SequencedBackend((StreamChunk("I opened VLC media player."),))
    daemon = open_daemon_services(tmp_path, sequenced=model, opened_apps=_Systemd(VLC))
    _installed(tmp_path)
    daemon.services.app_catalog.refresh()
    try:
        await handle_utterance(daemon.services, "which apps did you open?", principal="user:local")
    finally:
        daemon.close()

    (body,) = model.bodies_for(REASONER)
    assert "Apps Orvane opened that are still running: VLC media player." in json.dumps(body)
