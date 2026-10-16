"""Record each voice turn's latency waterfall in the Ledger (ADR 0010)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Final, final

from orvane.kernel.data_classes import DataClass
from orvane.kernel.event_types import Empty
from orvane.kernel.events import EventDraft, SessionId
from orvane.kernel.registry import EventSpec
from orvane.kernel.writer import EventWriter
from orvane.voice.event_types import VOICE_TURN_EVENT_TYPE, StageTimingRecord, VoiceTurnPayload
from orvane.voice.ports import TurnRecord

VOICE_TURN_SPEC: Final = EventSpec(
    event_type=VOICE_TURN_EVENT_TYPE,
    payload=VoiceTurnPayload,
    meta=Empty,
    data_classes=frozenset({DataClass.PERSONAL}),
    actors=r"^user$",
)
"""One voice turn's outcome and stage timings. When someone spoke is personal, so the record
is encrypted and shredded with the session, and nothing about it is left in plaintext."""

VOICE_EVENT_SPECS: Final = (VOICE_TURN_SPEC,)


def voice_turn_draft(*, session: SessionId, record: TurnRecord) -> EventDraft:
    """Build the Ledger draft for one finished turn.

    Args:
        session: The session the turn belongs to.
        record: The turn's outcome and waterfall.

    Returns:
        A `voice.turn` draft with the whole record in its encrypted payload.
    """
    payload = VoiceTurnPayload(
        turn=record.turn,
        outcome=record.outcome,
        stages=tuple(
            StageTimingRecord(stage=step.stage, elapsed_us=step.elapsed_us)
            for step in record.waterfall.steps
        ),
    )
    return EventDraft(
        session=session,
        type=VOICE_TURN_EVENT_TYPE,
        data_class=DataClass.PERSONAL,
        payload=payload.model_dump(mode="json"),
        meta={},
    )


@final
class LedgerTurnRecorder:
    """A `TurnRecorder` that appends `voice.turn` events through an attributed writer."""

    def __init__(self, writer: EventWriter, *, session: Callable[[], SessionId]) -> None:
        """Bind the recorder.

        Args:
            writer: Appends under the user's principal; turns are the user's own speech.
            session: Returns the daemon's current session, which can change between turns.
        """
        self._writer = writer
        self._session = session

    async def record(self, record: TurnRecord) -> None:
        """Append `record` to the current session.

        Raises:
            Whatever the writer raises; for the Ledger, see `Ledger.append`.
        """
        await self._writer.append(voice_turn_draft(session=self._session(), record=record))
