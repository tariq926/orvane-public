"""Exposure: Orvane is reachable only from this computer (U21; run on its own in CI).

Three layers: the server refuses any non-loopback address; a running daemon server is checked
in the kernel's own socket tables; and no module except the two sanctioned ones can open a
listener at all, so a new one cannot slip in without this test failing.
"""

from __future__ import annotations

import ast
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fakes.audit import sound_facts
from fakes.daemon import DaemonUnderTest, open_daemon_services

from orvane.cognition.tiers import OllamaSettings
from orvane.common.loopback import LoopbackError, LoopbackServer, Request, Response
from orvane.glassbox.self_audit import Listener, Status, audit
from orvane_daemon.api import DaemonApi
from orvane_daemon.doctor import daemon_listeners
from orvane_daemon.main import DEFAULT_HOST

pytestmark = pytest.mark.exposure

ROOT = Path(__file__).resolve().parents[2]
SANCTIONED_LISTENERS = {
    Path("packages/orvane/common/loopback.py"),  # the daemon API: loopback TCP only
    Path("packages/orvane/voice/transport.py"),  # the voice socket: a private Unix socket
}
LISTENING_CALLS = {"start_server", "start_unix_server", "create_server", "bind", "listen"}


async def _nothing(_request: Request) -> Response:
    return Response.json(200, {})


@pytest.mark.parametrize(
    "host",
    [
        "0.0.0.0",  # noqa: S104 - an exposure that must be refused
        "::",
        "192.168.1.20",
        "10.0.0.5",
        "::ffff:192.168.1.20",
        "localhost",
        "",
    ],
)
def test_the_server_refuses_every_address_beyond_loopback(host: str) -> None:
    with pytest.raises(LoopbackError):
        LoopbackServer(host, 0, _nothing)


@pytest.fixture
async def daemon(tmp_path: Path) -> AsyncIterator[DaemonUnderTest]:
    opened = open_daemon_services(tmp_path)
    yield opened
    opened.close()


async def test_a_running_daemon_listens_on_loopback_only(daemon: DaemonUnderTest) -> None:
    server = LoopbackServer(DEFAULT_HOST, 0, DaemonApi(daemon.services, "exposure-bearer"))
    await server.start()
    try:
        port = server.port
        listeners = daemon_listeners()
    finally:
        await server.stop()

    assert listeners is not None, "the kernel socket tables could not be read"
    assert Listener(DEFAULT_HOST, port) in listeners
    report = audit(sound_facts(listeners=listeners))
    assert next(f.status for f in report.findings if f.check == "loopback_only") is Status.OK


@pytest.mark.parametrize("url", ["http://0.0.0.0:11434", "http://192.168.1.5:11434"])
def test_the_model_runtime_must_be_on_loopback_too(url: str) -> None:
    with pytest.raises(ValueError, match="loopback"):
        OllamaSettings.model_validate(
            {"kind": "ollama", "base_url": url, "keep_alive": "30m", "trusted_users": []}
        )


def test_no_module_but_the_sanctioned_ones_opens_a_listener() -> None:
    offenders: list[str] = []
    for source in sorted((ROOT / "packages").rglob("*.py")) + sorted((ROOT / "apps").rglob("*.py")):
        relative = source.relative_to(ROOT)
        if relative in SANCTIONED_LISTENERS or "/tests/" in str(relative):
            continue
        tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(relative))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in LISTENING_CALLS
            ):
                offenders.append(f"{relative}:{node.lineno} .{node.func.attr}()")

    assert offenders == [], "a listener outside the sanctioned modules:\n" + "\n".join(offenders)


async def test_the_health_badge_reports_the_audit(daemon: DaemonUnderTest) -> None:
    api = DaemonApi(daemon.services, "exposure-bearer")
    daemon.services.audit_status = Status.WARN

    response = await api(
        Request("GET", "/v1/health", {"authorization": "Bearer exposure-bearer"}, b"")
    )

    assert json.loads(response.body)["audit"] == "warn"
