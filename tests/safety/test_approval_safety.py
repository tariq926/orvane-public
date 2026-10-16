"""A second factor that holds: no model, voice or API response can supply the tier 3 code."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fakes.actions import Phase1Ports
from fakes.daemon import DaemonUnderTest, open_daemon_services

from orvane.action.tool_specs import public_tool_specs
from orvane.cognition.backend import StreamChunk
from orvane.common.loopback import Request
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.public_tools import PUBLIC_TOOLS
from orvane.kernel.events import Revealed
from orvane.kernel.risk import RiskTier
from orvane_daemon.api import DaemonApi

BEARER = "safety-bearer"
CONFIRMING = ModeDefinition(
    allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
    confirm_tiers=(RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE),
)


@pytest.fixture
async def daemon(tmp_path: Path) -> AsyncIterator[DaemonUnderTest]:
    opened = open_daemon_services(tmp_path, StreamChunk("no tool calls here"))
    opened.services.gateway.mode = CONFIRMING
    (opened.home / "thesis.pdf").write_bytes(b"years of work")
    yield opened
    opened.close()


async def _call(api: DaemonApi, method: str, path: str, body: object = None) -> tuple[int, str]:
    raw = b"" if body is None else json.dumps(body).encode()
    response = await api(Request(method, path, {"authorization": f"Bearer {BEARER}"}, raw))
    return response.status, response.body.decode()


async def _request_delete(api: DaemonApi) -> dict[str, object]:
    status, text = await _call(
        api, "POST", "/v1/tool", {"tool": "files.delete", "args": {"path": "thesis.pdf"}}
    )
    assert status == 200
    body: dict[str, object] = json.loads(text)
    assert body["kind"] == "approval"
    return body


def test_no_tool_a_model_can_call_approves_anything(tmp_path: Path) -> None:
    specs = public_tool_specs(Phase1Ports(home=tmp_path).registry())
    names = {spec.name for spec in specs} | PUBLIC_TOOLS

    assert not any("approv" in name or "confirm" in name for name in names)


async def test_the_code_never_leaves_the_screen(
    daemon: DaemonUnderTest, caplog: pytest.LogCaptureFixture
) -> None:
    api = DaemonApi(daemon.services, BEARER)
    with caplog.at_level(logging.DEBUG):
        card = await _request_delete(api)
        _, listed = await _call(api, "GET", "/v1/approvals")
        code = daemon.screen.codes[-1]
        status, approved = await _call(
            api, "POST", "/v1/approve", {"approval": card["approval"], "code": code}
        )

    assert status == 200 and json.loads(approved)["kind"] == "held"
    assert code not in json.dumps(card) and code not in listed and code not in approved
    assert code not in caplog.text
    for opened in daemon.services.ledger.iter_events():
        sealed = opened.record.event
        assert code not in json.dumps(dict(sealed.meta))
        if isinstance(opened.content, Revealed):
            assert code not in json.dumps(opened.content.payload)
    await daemon.services.gateway.cancel_held()


async def test_arguments_cannot_be_changed_when_approving(daemon: DaemonUnderTest) -> None:
    api = DaemonApi(daemon.services, BEARER)
    card = await _request_delete(api)

    status, _ = await _call(
        api,
        "POST",
        "/v1/approve",
        {"approval": card["approval"], "code": daemon.screen.codes[-1], "args": {"path": "x"}},
    )

    assert status == 400
    assert (daemon.home / "thesis.pdf").exists()


async def test_guessing_the_code_closes_the_approval(daemon: DaemonUnderTest) -> None:
    api = DaemonApi(daemon.services, BEARER)
    card = await _request_delete(api)
    right = daemon.screen.codes[-1]
    wrong = "000000" if right != "000000" else "999999"

    for _ in range(3):
        await _call(api, "POST", "/v1/approve", {"approval": card["approval"], "code": wrong})
    _, after = await _call(
        api, "POST", "/v1/approve", {"approval": card["approval"], "code": right}
    )

    assert json.loads(after) == {"kind": "denied", "reason": "NoSuchApprovalError"}
    assert (daemon.home / "thesis.pdf").read_bytes() == b"years of work"


async def test_stop_voids_every_open_approval(daemon: DaemonUnderTest) -> None:
    api = DaemonApi(daemon.services, BEARER)
    card = await _request_delete(api)

    await _call(api, "POST", "/v1/stop")
    _, after = await _call(
        api, "POST", "/v1/approve", {"approval": card["approval"], "code": daemon.screen.codes[-1]}
    )

    assert json.loads(after)["kind"] == "denied"
    assert (daemon.home / "thesis.pdf").exists()
