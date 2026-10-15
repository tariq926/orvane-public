"""Portal GlobalShortcuts mapping and helpers (ADR 0016)."""

from __future__ import annotations

import pytest

from orvane_audio.errors import PortalShortcutsError
from orvane_audio.portal_shortcuts import (
    DICTATE_ID,
    PTT_ID,
    STOP_ID,
    PortalShortcuts,
    decode_portal_signal,
    request_object_path,
    session_handle_from_results,
    try_open_portal,
)
from orvane_audio.shortcuts import (
    QueueShortcuts,
    ShortcutKind,
    open_shortcuts,
    shortcut_preference,
)


def test_request_object_path_strips_colon_and_dots() -> None:
    assert (
        request_object_path(":1.42", "orvane_cs_ab")
        == "/org/freedesktop/portal/desktop/request/1_42/orvane_cs_ab"
    )


@pytest.mark.parametrize(
    ("shortcut_id", "activated", "kind"),
    [
        (PTT_ID, True, ShortcutKind.PTT_DOWN),
        (PTT_ID, False, ShortcutKind.PTT_UP),
        (DICTATE_ID, True, ShortcutKind.DICTATE_DOWN),
        (DICTATE_ID, False, ShortcutKind.DICTATE_UP),
        (STOP_ID, True, ShortcutKind.STOP),
    ],
)
def test_decode_portal_signal(shortcut_id: str, activated: bool, kind: ShortcutKind) -> None:
    event = decode_portal_signal(shortcut_id, activated=activated)
    assert event is not None
    assert event.kind is kind


def test_decode_portal_ignores_unknown_and_stop_release() -> None:
    assert decode_portal_signal("other.app", activated=True) is None
    assert decode_portal_signal(STOP_ID, activated=False) is None


def test_session_handle_from_results() -> None:
    assert (
        session_handle_from_results({"session_handle": ("s", "/org/portal/session/1")})
        == "/org/portal/session/1"
    )


def test_session_handle_rejects_malformed() -> None:
    with pytest.raises(PortalShortcutsError):
        session_handle_from_results({})
    with pytest.raises(PortalShortcutsError):
        session_handle_from_results({"session_handle": ("s", "")})
    with pytest.raises(PortalShortcutsError):
        session_handle_from_results({"session_handle": "bare"})


def test_shortcut_preference_defaults_to_auto() -> None:
    assert shortcut_preference({}) == "auto"


def test_shortcut_preference_accepts_known_values() -> None:
    assert shortcut_preference({"ORVANE_SHORTCUTS": "portal"}) == "portal"
    assert shortcut_preference({"ORVANE_SHORTCUTS": "terminal"}) == "terminal"


def test_unknown_shortcut_preference_falls_back_to_auto(caplog: pytest.LogCaptureFixture) -> None:
    assert shortcut_preference({"ORVANE_SHORTCUTS": "yubikey"}) == "auto"
    assert "audio.shortcuts_preference_unknown" in caplog.text


async def test_try_open_portal_returns_none_when_start_fails(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def boom(self: PortalShortcuts) -> None:
        raise PortalShortcutsError("no session bus")

    async def quiet_close(self: PortalShortcuts) -> None:
        return None

    monkeypatch.setattr(PortalShortcuts, "start", boom)
    monkeypatch.setattr(PortalShortcuts, "aclose", quiet_close)
    assert await try_open_portal() is None
    assert "audio.portal_shortcuts_unavailable" in caplog.text


async def test_open_shortcuts_prefers_portal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Portal:
        closed = False

        async def aclose(self) -> None:
            self.closed = True

        def events(self) -> object:
            raise AssertionError("not used")

    portal = _Portal()

    async def fake_portal() -> _Portal:
        return portal

    monkeypatch.setattr("orvane_audio.portal_shortcuts.try_open_portal", fake_portal)
    async with open_shortcuts(environ={"ORVANE_SHORTCUTS": "auto"}) as source:
        assert source is portal
    assert portal.closed is True


async def test_open_shortcuts_portal_only_yields_none_when_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def none_portal() -> None:
        return None

    monkeypatch.setattr("orvane_audio.portal_shortcuts.try_open_portal", none_portal)
    async with open_shortcuts(environ={"ORVANE_SHORTCUTS": "portal"}) as source:
        assert source is None


async def test_open_shortcuts_terminal_skips_portal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = False

    async def must_not_run() -> QueueShortcuts | None:
        nonlocal called
        called = True
        return None

    monkeypatch.setattr("orvane_audio.portal_shortcuts.try_open_portal", must_not_run)

    class _NoTty:
        def isatty(self) -> bool:
            return False

    async with open_shortcuts(
        environ={"ORVANE_SHORTCUTS": "terminal"},
        stdin=_NoTty(),  # type: ignore[arg-type]
    ) as source:
        assert source is None
    assert called is False
