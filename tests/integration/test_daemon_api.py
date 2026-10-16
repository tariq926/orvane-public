"""HTTP integration against the loopback daemon with a scripted model backend."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fakes import StaticMasterKeySource
from fakes.scripted_backend import STOP, ScriptedBackend, scripted_model_client

from orvane.cognition.backend import StreamChunk
from orvane.cognition.messages import ToolCall
from orvane.common.loopback import LoopbackServer
from orvane.kernel.bus import EventBus
from orvane.kernel.events import SessionId
from orvane_daemon.api import DaemonApi
from orvane_daemon.composition import ServiceDeps, build_services
from orvane_daemon.stack import new_session_id, open_ledger

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"
TEST_BEARER = "integration-test-bearer"


@pytest.fixture
async def daemon_url(tmp_path: Path) -> str:
    """Start a daemon on an ephemeral loopback port."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    applications = tmp_path / "applications"
    applications.mkdir()
    ledger = open_ledger(data_dir=data_dir, master_keys=StaticMasterKeySource())
    bus = EventBus(ledger)
    session = new_session_id()
    backend = ScriptedBackend(StreamChunk("Hello from the reasoner."), STOP)
    deps = ServiceDeps(
        config_dir=CONFIG_DIR,
        home=home,
        applications=applications,
        bus=bus,
        ledger=ledger,
        session=session,
        data_dir=data_dir,
        trash=home / ".local/share/Trash",
        model_client=scripted_model_client(backend),
    )
    services, _http = build_services(deps)
    api = DaemonApi(services, TEST_BEARER)
    server = LoopbackServer("127.0.0.1", 0, api)
    await server.start()
    url = f"http://127.0.0.1:{server.port}"
    try:
        yield url
    finally:
        await server.stop()
        bus.close()
        ledger.close()


@pytest.mark.asyncio
async def test_health_requires_auth(daemon_url: str) -> None:
    async with httpx.AsyncClient(base_url=daemon_url, timeout=5.0) as client:
        denied = await client.get("/v1/health")
        assert denied.status_code == 401
        ok = await client.get("/v1/health", headers={"Authorization": f"Bearer {TEST_BEARER}"})
        assert ok.status_code == 200
        body = ok.json()
        assert body["status"] == "ok"
        assert str(body["session"]).startswith("ses_")


@pytest.mark.asyncio
async def test_reflex_time_over_http(daemon_url: str) -> None:
    async with httpx.AsyncClient(base_url=daemon_url, timeout=5.0) as client:
        response = await client.post(
            "/v1/utterance",
            headers={"Authorization": f"Bearer {TEST_BEARER}"},
            json={"text": "what time is it"},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["kind"] == "reply"
        assert "It is" in payload["text"]


@pytest.mark.asyncio
async def test_reasoner_reply_without_ollama(daemon_url: str) -> None:
    async with httpx.AsyncClient(base_url=daemon_url, timeout=5.0) as client:
        response = await client.post(
            "/v1/utterance",
            headers={"Authorization": f"Bearer {TEST_BEARER}"},
            json={"text": "tell me a joke about compilers"},
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["kind"] == "reply"
        assert payload["text"] == "Hello from the reasoner."


@pytest.mark.asyncio
async def test_reasoner_tool_call_create_folder(tmp_path: Path) -> None:
    data_dir = tmp_path / "data2"
    data_dir.mkdir()
    home = tmp_path / "home2"
    home.mkdir()
    applications = tmp_path / "applications2"
    applications.mkdir()
    ledger = open_ledger(data_dir=data_dir, master_keys=StaticMasterKeySource())
    bus = EventBus(ledger)
    session = SessionId("ses_tool_demo")
    call = ToolCall(name="files.create_folder", arguments={"path": "Orvane Demo"})
    backend = ScriptedBackend(StreamChunk("", (call,)), STOP)
    deps = ServiceDeps(
        config_dir=CONFIG_DIR,
        home=home,
        applications=applications,
        bus=bus,
        ledger=ledger,
        session=session,
        data_dir=data_dir,
        trash=home / ".local/share/Trash",
        model_client=scripted_model_client(backend),
    )
    services, _http = build_services(deps)
    api = DaemonApi(services, TEST_BEARER)
    server = LoopbackServer("127.0.0.1", 0, api)
    await server.start()
    url = f"http://127.0.0.1:{server.port}"
    try:
        async with httpx.AsyncClient(base_url=url, timeout=10.0) as client:
            response = await client.post(
                "/v1/utterance",
                headers={"Authorization": f"Bearer {TEST_BEARER}"},
                json={"text": "please make a folder called Orvane Demo"},
            )
            assert response.status_code == 200
            payload = response.json()
            assert payload["kind"] == "action"
            assert payload["tool"] == "files.create_folder"
        assert (home / "Orvane Demo").is_dir()
    finally:
        await server.stop()
        bus.close()
        ledger.close()


AUTH = {"Authorization": f"Bearer {TEST_BEARER}"}


@pytest.mark.asyncio
async def test_actions_are_listed_and_undone_by_id_over_http(
    daemon_url: str, tmp_path: Path
) -> None:
    async with httpx.AsyncClient(base_url=daemon_url, timeout=10.0) as client:
        for name in ("First", "Second"):
            made = await client.post(
                "/v1/tool",
                headers=AUTH,
                json={"tool": "files.create_folder", "args": {"path": name}},
            )
            assert made.json()["kind"] == "action"

        listed = (await client.get("/v1/undo", headers=AUTH)).json()
        assert listed["kind"] == "undo_list"
        assert [a["args"] for a in listed["actions"]] == [{"path": "Second"}, {"path": "First"}]
        first = listed["actions"][1]["action"]

        undone = await client.post("/v1/undo", headers=AUTH, json={"action": first})
        assert undone.json()["kind"] == "action"
        assert not (tmp_path / "home" / "First").exists()
        assert (tmp_path / "home" / "Second").is_dir()

        await client.post("/v1/undo", headers=AUTH)
        nothing = (await client.post("/v1/undo", headers=AUTH)).json()
        assert nothing == {"kind": "cannot_undo", "tool": None, "reversibility": None}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [b"[]", b'{"action": 3}', b'{"action": "x", "tool": "files.move"}', b"not json"]
)
async def test_a_malformed_undo_request_is_refused(daemon_url: str, body: bytes) -> None:
    async with httpx.AsyncClient(base_url=daemon_url, timeout=5.0) as client:
        response = await client.post("/v1/undo", headers=AUTH, content=body)

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_panic_and_resume_over_http(daemon_url: str) -> None:
    async with httpx.AsyncClient(base_url=daemon_url, timeout=10.0) as client:
        stopped = (await client.post("/v1/stop", headers=AUTH)).json()
        panicked = (await client.post("/v1/panic", headers=AUTH)).json()
        refused = (
            await client.post(
                "/v1/tool",
                headers=AUTH,
                json={"tool": "files.create_folder", "args": {"path": "Blocked"}},
            )
        ).json()
        resumed = (await client.post("/v1/resume", headers=AUTH)).json()
        allowed = (
            await client.post(
                "/v1/tool",
                headers=AUTH,
                json={"tool": "files.create_folder", "args": {"path": "Allowed"}},
            )
        ).json()

    assert stopped == {"kind": "stopped", "cancelled": 0, "safe_mode": False}
    assert panicked == {"kind": "stopped", "cancelled": 0, "safe_mode": True}
    assert refused == {"kind": "denied", "reason": "SafeModeError"}
    assert resumed == {"kind": "resumed"}
    assert allowed["kind"] == "action"


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["/v1/stop", "/v1/panic", "/v1/resume"])
async def test_the_kill_switch_routes_need_the_client_token(daemon_url: str, route: str) -> None:
    async with httpx.AsyncClient(base_url=daemon_url, timeout=5.0) as client:
        assert (await client.post(route)).status_code == 401


@pytest.mark.asyncio
async def test_the_confirmed_field_can_no_longer_skip_confirmation(daemon_url: str) -> None:
    async with httpx.AsyncClient(base_url=daemon_url, timeout=5.0) as client:
        response = await client.post(
            "/v1/tool",
            headers=AUTH,
            json={"tool": "files.create_folder", "args": {"path": "X"}, "confirmed": True},
        )

    assert response.status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [b"{}", b'{"approval": 3}', b'{"approval": "apr_x", "args": {}}', b"[]", b"nope"],
)
async def test_a_malformed_approval_is_refused(daemon_url: str, body: bytes) -> None:
    async with httpx.AsyncClient(base_url=daemon_url, timeout=5.0) as client:
        response = await client.post("/v1/approve", headers=AUTH, content=body)

    assert response.status_code == 400
