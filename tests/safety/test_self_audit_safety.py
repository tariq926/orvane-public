"""An unsafe installation stops the daemon before it serves anything (ADR 0024)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fakes.daemon import DaemonUnderTest, open_daemon_services

from orvane.common.loopback import Request
from orvane.glassbox.errors import SelfAuditFailedError
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.self_audit import Status
from orvane.kernel.risk import RiskTier
from orvane_daemon.api import DaemonApi
from orvane_daemon.main import _audit_or_refuse

BEARER = "audit-bearer"


def _private_config(root: Path) -> Path:
    """A config folder only its owner can change, with the shipped model manifest."""
    config = root / "config"
    config.mkdir()
    config.chmod(0o755)
    (config / "modes.yaml").write_text("default: {allow_tiers: [0, 1]}\n")
    shipped = Path(__file__).resolve().parents[2] / "config" / "model-manifest.yaml"
    (config / "model-manifest.yaml").write_text(shipped.read_text())
    for name in ("modes.yaml", "model-manifest.yaml"):
        (config / name).chmod(0o644)
    return config


@pytest.fixture
async def daemon(tmp_path: Path) -> AsyncIterator[DaemonUnderTest]:
    config = _private_config(tmp_path)
    opened = open_daemon_services(tmp_path)
    opened.services.config_dir = config
    yield opened
    opened.close()


async def test_a_sound_installation_starts_and_shows_its_badge(daemon: DaemonUnderTest) -> None:
    await _audit_or_refuse(daemon.services, daemon.services.config_dir)

    api = DaemonApi(daemon.services, BEARER)
    health = await api(Request("GET", "/v1/health", {"authorization": f"Bearer {BEARER}"}, b""))
    assert json.loads(health.body)["audit"] in {Status.OK.value, Status.WARN.value}


async def test_a_ledger_others_can_read_stops_the_daemon(daemon: DaemonUnderTest) -> None:
    (daemon.services.data_dir / "ledger.db").chmod(0o644)

    with pytest.raises(SelfAuditFailedError):
        await _audit_or_refuse(daemon.services, daemon.services.config_dir)
    assert daemon.services.audit_status is Status.FAIL


async def test_config_others_can_change_stops_the_daemon(daemon: DaemonUnderTest) -> None:
    (daemon.services.config_dir / "modes.yaml").chmod(0o646)  # writable by every user

    with pytest.raises(SelfAuditFailedError):
        await _audit_or_refuse(daemon.services, daemon.services.config_dir)


async def test_a_mode_running_tier_3_unconfirmed_stops_the_daemon(daemon: DaemonUnderTest) -> None:
    daemon.services.modes.modes["loose"] = ModeDefinition(
        allow_tiers=(RiskTier.OBSERVE, RiskTier.DESTRUCTIVE)
    )

    with pytest.raises(SelfAuditFailedError):
        await _audit_or_refuse(daemon.services, daemon.services.config_dir)


async def test_the_full_audit_never_reports_a_key(daemon: DaemonUnderTest) -> None:
    api = DaemonApi(daemon.services, BEARER)

    response = await api(
        Request("GET", "/v1/doctor/security", {"authorization": f"Bearer {BEARER}"}, b"")
    )

    body = json.loads(response.body)
    assert body["kind"] == "audit"
    assert {f["check"] for f in body["findings"]} >= {"keys", "private_data", "models"}
    assert "secret-value-of" not in response.body.decode()
