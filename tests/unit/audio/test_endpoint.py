"""Endpointing: hysteresis, the stricter barge-in bar, the turn limit and bad settings."""

from __future__ import annotations

import math
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from orvane.voice.protocol import MAX_ENDPOINT_US
from orvane.voice.session import MAX_TURN_AUDIO_BYTES
from orvane_audio.endpoint import (
    ECHO_CANCELLED,
    EndpointConfig,
    Endpointer,
    TurnEnded,
    TurnStarted,
    endpoint_config,
)
from orvane_audio.errors import AudioConfigError
from orvane_audio.vad import FRAME_BYTES, FRAME_US

CONFIG = EndpointConfig()
SPEECH = 0.9
QUIET = 0.05


def _feed(
    endpointer: Endpointer, probabilities: list[float], *, playing: bool = False
) -> list[TurnStarted | TurnEnded | None]:
    return [endpointer.push(p, playing=playing) for p in probabilities]


def _started(endpointer: Endpointer) -> None:
    _feed(endpointer, [SPEECH] * CONFIG.start_frames)
    assert endpointer.speaking


def test_a_run_of_speech_starts_a_turn_on_its_last_frame() -> None:
    endpointer = Endpointer(CONFIG)

    events = _feed(endpointer, [SPEECH] * CONFIG.start_frames)

    assert events[:-1] == [None] * (CONFIG.start_frames - 1)
    assert events[-1] == TurnStarted()
    assert endpointer.speaking


def test_a_run_broken_by_one_quiet_frame_starts_over() -> None:
    endpointer = Endpointer(CONFIG)
    almost = [SPEECH] * (CONFIG.start_frames - 1)

    events = _feed(endpointer, [*almost, QUIET, *almost])

    assert set(events) == {None}
    assert not endpointer.speaking


def test_a_run_of_quiet_ends_the_turn_and_reports_how_long_it_waited() -> None:
    endpointer = Endpointer(CONFIG)
    _started(endpointer)

    events = _feed(endpointer, [QUIET] * CONFIG.end_frames)

    assert events[-1] == TurnEnded(endpoint_us=CONFIG.end_frames * FRAME_US)
    assert set(events[:-1]) == {None}
    assert not endpointer.speaking


def test_probabilities_between_the_thresholds_neither_start_nor_end_a_turn() -> None:
    between = (CONFIG.start_threshold + CONFIG.end_threshold) / 2
    outside = Endpointer(CONFIG)
    inside = Endpointer(CONFIG)
    _started(inside)

    assert set(_feed(outside, [between] * 100)) == {None}
    assert set(_feed(inside, [between] * 100)) == {None}
    assert inside.speaking
    assert not outside.speaking


def test_speech_during_a_turn_restarts_the_quiet_run() -> None:
    endpointer = Endpointer(CONFIG)
    _started(endpointer)
    almost = [QUIET] * (CONFIG.end_frames - 1)

    events = _feed(endpointer, [*almost, SPEECH, *almost])

    assert set(events) == {None}
    assert endpointer.speaking


def test_over_a_reply_an_ordinary_start_is_not_enough() -> None:
    endpointer = Endpointer(CONFIG)
    ordinary = (CONFIG.start_threshold + CONFIG.barge_in_threshold) / 2

    events = _feed(endpointer, [ordinary] * 100, playing=True)

    assert set(events) == {None}


def test_over_a_reply_a_short_burst_is_not_enough() -> None:
    endpointer = Endpointer(CONFIG)

    events = _feed(endpointer, [SPEECH] * (CONFIG.barge_in_frames - 1), playing=True)

    assert set(events) == {None}


def test_over_a_reply_strong_and_sustained_speech_barges_in() -> None:
    endpointer = Endpointer(CONFIG)

    events = _feed(endpointer, [SPEECH] * CONFIG.barge_in_frames, playing=True)

    assert events[-1] == TurnStarted()


def test_a_turn_that_never_pauses_is_ended_within_one_daemon_turn() -> None:
    endpointer = Endpointer(CONFIG)
    _started(endpointer)

    events = _feed(endpointer, [SPEECH] * CONFIG.max_turn_frames)
    sent_frames = CONFIG.preroll_frames + events.index(TurnEnded(endpoint_us=0)) + 1

    assert sent_frames == CONFIG.max_turn_frames
    assert sent_frames * FRAME_BYTES <= MAX_TURN_AUDIO_BYTES


def test_reset_abandons_the_turn_and_any_partial_run() -> None:
    endpointer = Endpointer(CONFIG)
    _started(endpointer)
    _feed(endpointer, [QUIET] * (CONFIG.end_frames - 1))

    endpointer.reset()

    assert not endpointer.speaking
    assert set(_feed(endpointer, [SPEECH] * (CONFIG.start_frames - 1))) == {None}


@pytest.mark.parametrize("probability", [-0.01, 1.01, math.nan, math.inf])
def test_a_probability_outside_zero_to_one_is_refused(probability: float) -> None:
    with pytest.raises(ValueError, match="from 0 to 1"):
        Endpointer(CONFIG).push(probability, playing=False)


@given(
    st.lists(
        st.tuples(st.floats(min_value=0.0, max_value=1.0), st.booleans()),
        max_size=3000,
    )
)
def test_starts_and_ends_alternate_and_no_turn_outgrows_the_limit(
    frames: list[tuple[float, bool]],
) -> None:
    endpointer = Endpointer(CONFIG)
    in_turn = False
    turn_frames = 0

    for probability, playing in frames:
        event = endpointer.push(probability, playing=playing)
        if in_turn:
            turn_frames += 1
        if isinstance(event, TurnStarted):
            assert not in_turn
            in_turn, turn_frames = True, 0
        elif isinstance(event, TurnEnded):
            assert in_turn
            assert 0 <= event.endpoint_us <= MAX_ENDPOINT_US
            in_turn = False
        assert endpointer.speaking == in_turn
        assert CONFIG.preroll_frames + turn_frames <= CONFIG.max_turn_frames


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"end_threshold": 0.0}, "thresholds"),
        ({"end_threshold": 0.6}, "thresholds"),
        ({"barge_in_threshold": 0.4}, "thresholds"),
        ({"barge_in_threshold": 1.0}, "thresholds"),
        ({"start_frames": 0}, "at least 1"),
        ({"end_frames": 0}, "at least 1"),
        ({"barge_in_frames": 2}, "barge-in"),
        ({"end_frames": MAX_ENDPOINT_US // FRAME_US + 1}, "endpoint limit"),
        ({"preroll_frames": 8}, "pre-roll"),
        ({"max_turn_frames": 12}, "turn limit"),
        ({"max_turn_frames": MAX_TURN_AUDIO_BYTES // FRAME_BYTES + 1}, "turn limit"),
    ],
)
def test_inconsistent_settings_are_refused(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(AudioConfigError, match=message):
        EndpointConfig(**changes)


def test_the_defaults_are_valid_and_barge_in_needs_about_300_ms() -> None:
    assert 250_000 <= CONFIG.barge_in_frames * FRAME_US <= 350_000


# With echo cancellation


def test_the_settings_follow_whether_echo_is_cancelled() -> None:
    assert endpoint_config(echo_cancelled=True) is ECHO_CANCELLED
    assert endpoint_config(echo_cancelled=False) == EndpointConfig()


def test_open_mic_waits_longer_to_end_and_keeps_a_long_preroll() -> None:
    open_cfg = endpoint_config(echo_cancelled=True, open_mic=True)
    assert open_cfg.end_frames > ECHO_CANCELLED.end_frames
    assert open_cfg.preroll_frames > ECHO_CANCELLED.preroll_frames
    assert open_cfg.start_threshold <= ECHO_CANCELLED.start_threshold


def test_with_echo_cancelled_a_barge_in_is_easier_but_still_above_a_start() -> None:
    assert ECHO_CANCELLED.barge_in_threshold < CONFIG.barge_in_threshold
    assert ECHO_CANCELLED.barge_in_frames < CONFIG.barge_in_frames
    assert ECHO_CANCELLED.barge_in_threshold > ECHO_CANCELLED.start_threshold
    assert ECHO_CANCELLED.barge_in_frames > ECHO_CANCELLED.start_frames


def test_with_echo_cancelled_moderate_speech_over_a_reply_barges_in() -> None:
    endpointer = Endpointer(ECHO_CANCELLED)
    moderate = 0.7
    assert moderate < CONFIG.barge_in_threshold

    events = _feed(endpointer, [moderate] * ECHO_CANCELLED.barge_in_frames, playing=True)

    assert events[-1] == TurnStarted()


def test_with_echo_cancelled_residual_echo_below_the_bar_does_not_barge_in() -> None:
    endpointer = Endpointer(ECHO_CANCELLED)
    residue = 0.55
    assert ECHO_CANCELLED.start_threshold < residue < ECHO_CANCELLED.barge_in_threshold

    events = _feed(endpointer, [residue] * 100, playing=True)

    assert events == [None] * 100
