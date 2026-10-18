"""The Cloud Router decides, per request, whether the user's cloud model may answer (4.7)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from fakes import EPOCH_2026

from orvane.cloud_router.gemini import Usage
from orvane.cloud_router.meter import CLOUD_CALL_EVENT_TYPE, CloudMeter
from orvane.cloud_router.router import CloudRouter
from orvane.cloud_router.settings import CloudSettings, load_cloud_settings
from orvane.glassbox.egress_gate import Purpose
from orvane.kernel.bus import EventBus
from orvane.kernel.events import SessionId
from orvane.kernel.ledger import Ledger
from orvane.kernel.writer import EventWriter

SESSION = SessionId("ses_cloud")


def _settings(**changes: object) -> CloudSettings:
    return CloudSettings.model_validate(
        {"enabled": True, "provider": "gemini", "model": "gemini-3.5-flash", **changes}
    )


def _meter(ledger: Ledger, settings: CloudSettings) -> CloudMeter:
    """A meter on the test Ledger's own clock, so recorded calls fall on its day."""
    return CloudMeter(
        ledger,
        EventWriter(EventBus(ledger), actor="system"),
        settings,
        session=lambda: SESSION,
        clock=lambda: EPOCH_2026,
    )


def test_the_cloud_is_off_unless_the_user_turns_it_on(tmp_path: Path) -> None:
    settings = load_cloud_settings(tmp_path / "absent.yaml")

    assert not settings.enabled
    assert not settings.allow_personal


def test_shipped_settings_keep_the_cloud_off() -> None:
    shipped = load_cloud_settings(Path(__file__).resolve().parents[3] / "config" / "cloud.yaml")

    assert not shipped.enabled


async def test_an_explicit_request_uses_the_public_route(action_ledger: Ledger) -> None:
    settings = _settings()
    router = CloudRouter(settings, _meter(action_ledger, settings), has_key=lambda: True)

    assert router.route(requested=True) is Purpose.CLOUD_PUBLIC
    assert router.route(requested=False) is None


async def test_allowing_personal_data_lets_planning_use_the_cloud(action_ledger: Ledger) -> None:
    settings = _settings(allow_personal=True)
    router = CloudRouter(settings, _meter(action_ledger, settings), has_key=lambda: True)

    assert router.route(requested=False) is Purpose.CLOUD_PERSONAL
    assert router.route(requested=True) is Purpose.CLOUD_PERSONAL


@pytest.mark.parametrize(
    ("settings", "has_key"),
    [(_settings(enabled=False), True), (_settings(), False)],
)
async def test_off_or_without_a_key_everything_stays_local(
    action_ledger: Ledger, settings: CloudSettings, has_key: bool
) -> None:
    router = CloudRouter(settings, _meter(action_ledger, settings), has_key=lambda: has_key)

    assert router.route(requested=True) is None


async def test_the_daily_cap_sends_everything_back_local(action_ledger: Ledger) -> None:
    settings = _settings(daily_request_cap=2)
    meter = _meter(action_ledger, settings)
    router = CloudRouter(settings, meter, has_key=lambda: True)

    for _ in range(2):
        await meter.record(Usage(100, 20), route=Purpose.CLOUD_PUBLIC)

    assert router.route(requested=True) is None


async def test_the_meter_survives_a_restart_from_the_ledger(action_ledger: Ledger) -> None:
    settings = _settings(
        price_per_million_input_minor=10_000, price_per_million_output_minor=40_000
    )
    await _meter(action_ledger, settings).record(
        Usage(500_000, 250_000), route=Purpose.CLOUD_PUBLIC
    )

    restarted = _meter(action_ledger, settings)

    assert restarted.requests_today() == 1
    (event,) = [
        e for e in action_ledger.iter_events() if e.record.event.type == CLOUD_CALL_EVENT_TYPE
    ]
    assert event.record.event.meta["cost_minor"] == 5_000 + 10_000
    assert event.record.event.meta["input_tokens"] == 500_000


async def test_a_new_day_starts_a_new_count(action_ledger: Ledger) -> None:
    now = [datetime(2026, 10, 18, 23, 59, tzinfo=UTC)]
    settings = _settings(daily_request_cap=1)
    meter = CloudMeter(
        action_ledger,
        EventWriter(EventBus(action_ledger), actor="system"),
        settings,
        session=lambda: SESSION,
        clock=lambda: now[0],
    )
    await meter.record(Usage(1, 1), route=Purpose.CLOUD_PUBLIC)
    assert not meter.allows()

    now[0] = datetime(2026, 10, 19, 0, 1, tzinfo=UTC)

    assert meter.allows()
