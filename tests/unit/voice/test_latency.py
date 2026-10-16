"""Per-turn latency waterfall (blueprint section 9.1)."""

from __future__ import annotations

import pytest

from orvane.voice.errors import LatencyMarkError
from orvane.voice.latency import TARGET_TOTAL_US, Stage, TurnTimer

_US = 1_000


class _FakeMonotonic:
    """A monotonic clock the test advances by hand."""

    def __init__(self) -> None:
        self.reading_ns = 5_000_000_000

    def advance_ms(self, milliseconds: int) -> None:
        self.reading_ns += milliseconds * 1_000_000

    def monotonic_ns(self) -> int:
        return self.reading_ns


def test_a_model_turn_records_every_stage_against_the_previous_mark() -> None:
    clock = _FakeMonotonic()
    timer = TurnTimer(clock, endpoint_us=200 * _US)
    for stage, step_ms in [
        (Stage.TRANSCRIBED, 150),
        (Stage.ROUTED, 50),
        (Stage.FIRST_MODEL_TEXT, 250),
        (Stage.FIRST_AUDIO, 120),
    ]:
        clock.advance_ms(step_ms)
        timer.mark(stage)

    waterfall = timer.waterfall()

    assert [(s.stage, s.elapsed_us) for s in waterfall.steps] == [
        (Stage.TURN_ENDED, 200 * _US),
        (Stage.TRANSCRIBED, 150 * _US),
        (Stage.ROUTED, 50 * _US),
        (Stage.FIRST_MODEL_TEXT, 250 * _US),
        (Stage.FIRST_AUDIO, 120 * _US),
    ]
    assert waterfall.total_us == 770 * _US
    assert not waterfall.over_budget


def test_a_reflex_turn_may_skip_the_model_stage() -> None:
    clock = _FakeMonotonic()
    timer = TurnTimer(clock, endpoint_us=0)
    clock.advance_ms(10)
    timer.mark(Stage.ROUTED)
    clock.advance_ms(900)
    timer.mark(Stage.FIRST_AUDIO)

    waterfall = timer.waterfall()

    assert [s.stage for s in waterfall.steps] == [
        Stage.TURN_ENDED,
        Stage.ROUTED,
        Stage.FIRST_AUDIO,
    ]
    assert waterfall.total_us == 910 * _US
    assert waterfall.over_budget
    assert waterfall.total_us > TARGET_TOTAL_US


def test_a_new_timer_holds_only_the_endpoint_stage() -> None:
    waterfall = TurnTimer(_FakeMonotonic(), endpoint_us=180 * _US).waterfall()

    assert [(s.stage, s.elapsed_us) for s in waterfall.steps] == [(Stage.TURN_ENDED, 180 * _US)]
    assert waterfall.total_us == 180 * _US


def test_a_negative_endpoint_time_is_refused() -> None:
    with pytest.raises(LatencyMarkError):
        TurnTimer(_FakeMonotonic(), endpoint_us=-1)


@pytest.mark.parametrize("stage", [Stage.TURN_ENDED, Stage.TRANSCRIBED])
def test_marking_a_stage_already_marked_is_refused(stage: Stage) -> None:
    timer = TurnTimer(_FakeMonotonic(), endpoint_us=0)
    timer.mark(Stage.TRANSCRIBED)

    with pytest.raises(LatencyMarkError):
        timer.mark(stage)


def test_marking_an_earlier_stage_after_a_later_one_is_refused() -> None:
    timer = TurnTimer(_FakeMonotonic(), endpoint_us=0)
    timer.mark(Stage.ROUTED)

    with pytest.raises(LatencyMarkError):
        timer.mark(Stage.TRANSCRIBED)


def test_a_clock_that_runs_backwards_is_refused() -> None:
    clock = _FakeMonotonic()
    timer = TurnTimer(clock, endpoint_us=0)
    clock.advance_ms(-1)

    with pytest.raises(LatencyMarkError):
        timer.mark(Stage.TRANSCRIBED)


def test_a_refused_mark_leaves_the_recorded_waterfall_unchanged() -> None:
    clock = _FakeMonotonic()
    timer = TurnTimer(clock, endpoint_us=0)
    clock.advance_ms(30)
    timer.mark(Stage.ROUTED)

    with pytest.raises(LatencyMarkError):
        timer.mark(Stage.TRANSCRIBED)

    assert [s.stage for s in timer.waterfall().steps] == [Stage.TURN_ENDED, Stage.ROUTED]
