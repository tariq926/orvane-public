"""`orvane cloud status`: say plainly whether the cloud is on and what may leave (catalog 90)."""

from __future__ import annotations

from orvane.cloud_router.settings import CloudSettings
from orvane_cli.main import cloud_status_lines


def _settings(**overrides: object) -> CloudSettings:
    return CloudSettings.model_validate(
        {"enabled": True, "provider": "gemini", "model": "gemini-3.5-flash", **overrides}
    )


def test_off_says_nothing_is_sent() -> None:
    (first, *_) = cloud_status_lines(_settings(enabled=False), has_key=True)

    assert first.startswith("Cloud: off.")


def test_marked_requests_only_carry_public_data() -> None:
    text = "\n".join(cloud_status_lines(_settings(), has_key=True))

    assert "only for requests you mark" in text
    assert "Public data only" in text


def test_voice_first_says_spoken_requests_go_to_the_cloud() -> None:
    text = "\n".join(cloud_status_lines(_settings(prefer_cloud_for_voice=True), has_key=True))

    assert "everything you say" in text
    assert "falls back to the local model" in text
    assert "Sensitive and Secret data never" in text
    assert "Public data only" not in text


def test_all_planning_says_what_you_say_may_be_sent() -> None:
    text = "\n".join(cloud_status_lines(_settings(allow_personal=True), has_key=True))

    assert "Planning, including what you" in text
    assert "Sensitive and Secret data never" in text


def test_the_key_and_the_cap_are_reported() -> None:
    lines = cloud_status_lines(_settings(daily_request_cap=150), has_key=False)

    assert "Key: not set (orvane cloud key)." in lines
    assert "Daily cap: 150 requests." in lines
