"""Push-to-talk and stop key decoding (ADR 0016)."""

from __future__ import annotations

import pytest

from orvane_audio.shortcuts import (
    MicMode,
    QueueShortcuts,
    ShortcutEvent,
    ShortcutKind,
    decode_terminal_key,
    mic_mode,
)


def test_mic_mode_defaults_to_push_to_talk() -> None:
    assert mic_mode({}) is MicMode.PTT


def test_mic_mode_accepts_open() -> None:
    assert mic_mode({"ORVANE_MIC_MODE": "open"}) is MicMode.OPEN


def test_unknown_mic_mode_falls_back_to_ptt(caplog: pytest.LogCaptureFixture) -> None:
    assert mic_mode({"ORVANE_MIC_MODE": "shout"}) is MicMode.PTT
    assert "audio.mic_mode_unknown" in caplog.text


@pytest.mark.parametrize(
    ("char", "talking", "kind"),
    [
        (b" ", False, ShortcutKind.PTT_DOWN),
        (b" ", True, ShortcutKind.PTT_UP),
        (b"\r", False, ShortcutKind.PTT_DOWN),
        (b"\n", True, ShortcutKind.PTT_UP),
        (b"\x1b", True, ShortcutKind.STOP),
        (b"\x1b", False, ShortcutKind.STOP),
        (b"d", False, ShortcutKind.DICTATE_DOWN),
        (b"D", True, ShortcutKind.DICTATE_UP),
    ],
)
def test_terminal_keys(char: bytes, talking: bool, kind: ShortcutKind) -> None:
    dictating = kind is ShortcutKind.DICTATE_UP
    assert decode_terminal_key(char, talking=talking, dictating=dictating) == ShortcutEvent(kind)


def test_terminal_ignores_other_characters() -> None:
    assert decode_terminal_key(b"a", talking=False) is None


async def test_queue_shortcuts_delivers_events_in_order() -> None:
    keys = QueueShortcuts()
    keys.push(ShortcutEvent(ShortcutKind.PTT_DOWN))
    keys.push(ShortcutEvent(ShortcutKind.STOP))
    keys.close()

    assert [event.kind async for event in keys.events()] == [
        ShortcutKind.PTT_DOWN,
        ShortcutKind.STOP,
    ]
