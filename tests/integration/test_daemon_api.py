"""HTTP integration against the loopback daemon with a scripted model backend."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fakes import FakeMonotonicClock, RecordingSink
from fakes.scripted_backend import ScriptedBackend

from orvane.cognition.backend import StreamChunk
from orvane.cognition.client import ModelClient
from orvane.cognition.messages import StopReason, ToolCall
from orvane.cognition.tiers import ModelsConfig, Tier
from orvane.common.loopback import LoopbackServer
from orvane.kernel.bus import EventBus
from orvane.kernel.events import SessionId
from orvane.kernel.writer import EventWriter
from orvane_daemon.api import DaemonApi
from orvane_daemon.composition import ServiceDeps, build_services
from orvane_daemon.stack import new_session_id, open_ledger

MODELS_CONFIG = ModelsConfig.model_validate_json(
    json.dumps(
        {
            "backend": {
                "kind": "ollama",
                "base_url": "http://127.0.0.1:11434",
                "keep_alive": "30m",
                "trusted_users": [],
            },
            "default_model": "qwen3:4b",
            "tiers": {
                "router": {"model": "qwen3:0.6b", "temperature": 0.0, "num_ctx": 4096},
                "reasoner": {"model": "qwen3:4b", "temperature": 0.3, "num_ctx": 16384},
                "deep": {"model": "qwen3:4b", "temperature": 0.4, "num_ctx": 32768},
                "quarantine": {"model": "qwen3:1.7b", "temperature": 0.0, "num_ctx": 8192},
                "vision": {"model": None},
            },
        }
    ),
    strict=True,
)

STOP = StreamChunk("", stop_reason=StopReason.STOP)
REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"
TEST_BEARER = "integration-test-bearer"


def _writers() -> dict[Tier, EventWriter]:
    sink = RecordingSink()
    return {tier: EventWriter(sink, actor=tier.actor) for tier in Tier if tier != Tier.VISION}


def _model_client(backend: ScriptedBackend) -> ModelClient:
    return ModelClient(
        config=MODELS_CONFIG,
        backend=backend,
        clock=FakeMonotonicClock(),
        writers=_writers(),
    )


@pytest.fixture
async def daemon_url(tmp_path: Path) -> str:
    """Start a daemon on an ephemeral loopback port."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    applications = tmp_path / "applications"
    applications.mkdir()
    ledger = open_ledger(data_dir=data_dir)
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
        model_client=_model_client(backend),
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
    ledger = open_ledger(data_dir=data_dir)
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
        model_client=_model_client(backend),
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
