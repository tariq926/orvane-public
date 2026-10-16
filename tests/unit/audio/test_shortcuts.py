"""Push-to-talk and stop key decoding (ADR 0016)."""

from __future__ import annotations

import pytest

from orvane_audio.shortcuts import (
    REPEAT_GAP_S,
    KeyRepeatFilter,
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


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_a_held_key_toggles_once_however_long_it_repeats() -> None:
    # Holding Space: one press, a ~0.5 s repeat delay, then ~30 repeats a second.
    clock = _Clock()
    keys = KeyRepeatFilter(clock=clock)
    accepted = [keys.accept(b" ")]
    clock.now = 0.5
    for _ in range(45):
        accepted.append(keys.accept(b" "))
        clock.now += 0.033

    assert accepted.count(True) == 1


def test_deliberate_taps_each_count() -> None:
    clock = _Clock()
    keys = KeyRepeatFilter(clock=clock)

    first = keys.accept(b" ")
    clock.now = 3.0  # spoke for three seconds
    second = keys.accept(b" ")

    assert first and second


def test_a_different_key_is_never_taken_for_a_repeat() -> None:
    clock = _Clock()
    keys = KeyRepeatFilter(clock=clock)

    assert keys.accept(b" ")
    assert keys.accept(b"\x1b")  # Esc right after Space still stops
    assert keys.accept(b" ")


def test_a_repeat_after_a_pause_counts_again() -> None:
    clock = _Clock()
    keys = KeyRepeatFilter(clock=clock)
    keys.accept(b" ")
    clock.now = REPEAT_GAP_S - 0.01
    assert not keys.accept(b" ")
    clock.now += REPEAT_GAP_S + 0.01
    assert keys.accept(b" ")
