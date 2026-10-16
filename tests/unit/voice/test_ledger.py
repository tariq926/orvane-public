"""The `voice.turn` Ledger event: every turn's latency record (ADR 0010)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from fakes import RecordingSink

from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import InvalidEventError
from orvane.kernel.events import NewEvent, Revealed, SessionId
from orvane.kernel.ledger import Ledger
from orvane.kernel.registry import EventRegistry
from orvane.kernel.writer import EventWriter
from orvane.voice.event_types import VOICE_TURN_EVENT_TYPE
from orvane.voice.latency import LatencyWaterfall, Stage, StageTiming
from orvane.voice.ledger import (
    VOICE_EVENT_SPECS,
    VOICE_TURN_SPEC,
    LedgerTurnRecorder,
    voice_turn_draft,
)
from orvane.voice.ports import TurnOutcome, TurnRecord

GOLDEN = Path(__file__).parents[2] / "golden" / "voice" / f"{VOICE_TURN_EVENT_TYPE}.json"
REGISTRY = EventRegistry(VOICE_EVENT_SPECS)

_RECORD = TurnRecord(
    turn=3,
    outcome=TurnOutcome.SPOKEN,
    waterfall=LatencyWaterfall(
        steps=(
            StageTiming(Stage.TURN_ENDED, 150_000),
            StageTiming(Stage.TRANSCRIBED, 120_000),
            StageTiming(Stage.ROUTED, 900),
            StageTiming(Stage.FIRST_AUDIO, 95_000),
        )
    ),
)


def _event(payload: object, *, meta: object | None = None) -> NewEvent:
    return NewEvent.model_validate_json(
        json.dumps(
            {
                "session": "ses_1",
                "actor": "user",
                "type": VOICE_TURN_EVENT_TYPE,
                "data_class": "personal",
                "payload": payload,
                "meta": {} if meta is None else meta,
            }
        )
    )


@pytest.mark.parametrize(
    "case", json.loads(GOLDEN.read_text(encoding="utf-8")), ids=["spoken", "abandoned"]
)
def test_golden_records_still_validate(case: dict[str, object]) -> None:
    REGISTRY.validate(
        NewEvent.model_validate_json(json.dumps({**case, "type": VOICE_TURN_EVENT_TYPE}))
    )


def test_a_draft_carries_the_whole_record_in_the_encrypted_payload() -> None:
    draft = voice_turn_draft(session=SessionId("ses_1"), record=_RECORD)

    payload = VOICE_TURN_SPEC.parse_payload(draft.payload)

    assert draft.type == VOICE_TURN_EVENT_TYPE
    assert draft.data_class is DataClass.PERSONAL
    assert draft.meta == {}
    assert draft.undo is None
    assert payload.turn == 3
    assert payload.outcome is TurnOutcome.SPOKEN
    assert [(s.stage, s.elapsed_us) for s in payload.stages] == [
        (Stage.TURN_ENDED, 150_000),
        (Stage.TRANSCRIBED, 120_000),
        (Stage.ROUTED, 900),
        (Stage.FIRST_AUDIO, 95_000),
    ]


def _stages(*pairs: tuple[str, int]) -> list[dict[str, object]]:
    return [{"stage": stage, "elapsed_us": elapsed} for stage, elapsed in pairs]


@pytest.mark.parametrize(
    "payload",
    [
        {"turn": 1, "outcome": "spoken", "stages": []},
        {"turn": 1, "outcome": "spoken", "stages": _stages(("transcribed", 1))},
        {
            "turn": 1,
            "outcome": "spoken",
            "stages": _stages(("turn_ended", 1), ("routed", 1), ("transcribed", 1)),
        },
        {
            "turn": 1,
            "outcome": "spoken",
            "stages": _stages(("turn_ended", 1), ("routed", 1), ("routed", 1)),
        },
        {"turn": 1, "outcome": "spoken", "stages": _stages(("turn_ended", -1))},
        {"turn": -1, "outcome": "spoken", "stages": _stages(("turn_ended", 1))},
        {"turn": 1, "outcome": "lost", "stages": _stages(("turn_ended", 1))},
        {"turn": 1, "outcome": "spoken", "stages": _stages(("listening", 1))},
        {
            "turn": 1,
            "outcome": "spoken",
            "stages": _stages(("turn_ended", 1)),
            "transcript": "hello",
        },
    ],
)
def test_malformed_turn_records_are_refused(payload: object) -> None:
    with pytest.raises(InvalidEventError):
        REGISTRY.validate(_event(payload))


def test_turn_records_have_no_plaintext_metadata() -> None:
    payload = {"turn": 1, "outcome": "spoken", "stages": _stages(("turn_ended", 1))}

    with pytest.raises(InvalidEventError):
        REGISTRY.validate(_event(payload, meta={"outcome": "spoken"}))


def test_only_the_user_is_credited_with_a_turn() -> None:
    event = _event({"turn": 1, "outcome": "spoken", "stages": _stages(("turn_ended", 1))})

    with pytest.raises(InvalidEventError):
        REGISTRY.validate(event.model_copy(update={"actor": "model:reasoner"}))


async def test_the_recorder_appends_under_the_current_session() -> None:
    sink = RecordingSink()
    sessions = iter([SessionId("ses_a"), SessionId("ses_b")])
    recorder = LedgerTurnRecorder(EventWriter(sink, actor="user"), session=lambda: next(sessions))

    await recorder.record(_RECORD)
    await recorder.record(_RECORD)

    assert [event.session for event in sink.events] == ["ses_a", "ses_b"]
    assert {event.actor for event in sink.events} == {"user"}
    assert {event.type for event in sink.events} == {VOICE_TURN_EVENT_TYPE}


async def test_a_turn_record_survives_a_real_ledger_round_trip(
    open_ledger: Callable[..., Ledger],
) -> None:
    ledger = open_ledger(registry=REGISTRY)
    draft = voice_turn_draft(session=SessionId("ses_1"), record=_RECORD)

    record = ledger.append(draft.attributed_to("user"))
    [opened] = list(ledger.iter_events(session=SessionId("ses_1")))

    assert record.event.type == VOICE_TURN_EVENT_TYPE
    assert record.event.meta == {}
    assert isinstance(opened.content, Revealed)
    assert VOICE_TURN_SPEC.parse_payload(opened.content.payload).turn == 3
