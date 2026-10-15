"""Fixtures shared by the daemon integration tests."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fakes.daemon import DaemonUnderTest, OpenDaemon, open_daemon_services

from orvane.cognition.backend import StreamChunk


@pytest.fixture
def open_daemon(tmp_path: Path) -> Iterator[OpenDaemon]:
    """Opens daemon services whose model streams the given chunks; closes them afterwards."""
    opened: list[DaemonUnderTest] = []

    def open_one(*model: StreamChunk) -> DaemonUnderTest:
        root = tmp_path / f"daemon{len(opened)}"
        root.mkdir()
        opened.append(open_daemon_services(root, *model))
        return opened[-1]

    yield open_one
    for daemon in opened:
        daemon.close()
