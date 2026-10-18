"""The daemon uses the approval window only with a desktop to show it, unless switched off."""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes.daemon import open_daemon_services

from orvane_daemon.desktop_approval import ApprovalWindows
from orvane_daemon.main import approval_windows


@pytest.mark.parametrize(
    "environ",
    [
        {"WAYLAND_DISPLAY": "wayland-0"},
        {"DISPLAY": ":0"},
        {"DISPLAY": ":0", "ORVANE_APPROVAL_WINDOW": "on"},
    ],
)
async def test_a_desktop_gets_the_window(tmp_path: Path, environ: dict[str, str]) -> None:
    daemon = open_daemon_services(tmp_path)
    try:
        assert isinstance(approval_windows(daemon.services, environ), ApprovalWindows)
    finally:
        daemon.close()


@pytest.mark.parametrize(
    "environ",
    [{}, {"DISPLAY": ":0", "ORVANE_APPROVAL_WINDOW": "off"}, {"WAYLAND_DISPLAY": ""}],
    ids=["no-desktop", "switched-off", "empty-display"],
)
async def test_without_a_desktop_or_when_switched_off_the_terminal_is_used(
    tmp_path: Path, environ: dict[str, str]
) -> None:
    daemon = open_daemon_services(tmp_path)
    try:
        assert approval_windows(daemon.services, environ) is None
    finally:
        daemon.close()
