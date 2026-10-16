"""Ledger schema for `voice.turn`, the latency record of one voice turn (ADR 0010).

Schemas are frozen, forbid unknown fields and are validated in strict JSON mode, exactly as stored
records are decoded. Evolve them only compatibly (new optional fields with defaults);
`tests/golden/voice` pins the shape.
"""

from __future__ import annotations

from typing import Annotated, Final, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from orvane.voice.latency import Stage
from orvane.voice.ports import TurnOutcome
from orvane.voice.protocol import MAX_TURN

VOICE_TURN_EVENT_TYPE: Final = "voice.turn"

_STRICT: Final = ConfigDict(frozen=True, extra="forbid", strict=True)
_ORDER: Final = {stage: index for index, stage in enumerate(Stage)}


class StageTimingRecord(BaseModel):
    """One bar of the waterfall."""

    model_config = _STRICT

    stage: Stage
    elapsed_us: int = Field(ge=0, le=2**63 - 1)


class VoiceTurnPayload(BaseModel):
    """Encrypted payload: which turn, how it ended, and how long each stage took.

    Timings only; never what was said or answered.
    """

    model_config = _STRICT

    turn: int = Field(ge=0, le=MAX_TURN)
    outcome: TurnOutcome
    stages: Annotated[tuple[StageTimingRecord, ...], Field(min_length=1, max_length=len(Stage))]

    @model_validator(mode="after")
    def _in_pipeline_order(self) -> Self:
        if self.stages[0].stage is not Stage.TURN_ENDED:
            raise ValueError("a turn record starts with the end of speech")
        positions = [_ORDER[step.stage] for step in self.stages]
        if positions != sorted(set(positions)):
            raise ValueError("stages must be in pipeline order, each at most once")
        return self
