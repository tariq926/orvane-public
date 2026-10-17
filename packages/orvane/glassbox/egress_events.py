"""The Ledger's record of egress: each request the daemon's web client made (U14, 4.3).

The metadata says what it was for and whether the gate let it out; the host is browsing
history, so it is only in the encrypted payload, which a forget shreds.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Final, final

from pydantic import BaseModel, ConfigDict, Field

from orvane.glassbox.egress_gate import DenialReason, EgressRecord, Purpose, Reach
from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import EventDraft, SessionId
from orvane.kernel.registry import EventSpec
from orvane.kernel.writer import EventWriter

EGRESS_REQUEST_EVENT_TYPE: Final = "egress.request"


class EgressMeta(BaseModel):
    """Plaintext metadata of `egress.request`: structure only."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    purpose: Purpose
    reach: Reach
    allowed: bool
    reason: DenialReason | None = None


class EgressPayload(BaseModel):
    """Encrypted payload of `egress.request`: where it went."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    host: Annotated[str, Field(min_length=1, max_length=253)]


EGRESS_EVENT_SPECS: Final = (
    EventSpec(
        event_type=EGRESS_REQUEST_EVENT_TYPE,
        payload=EgressPayload,
        meta=EgressMeta,
        data_classes=frozenset({DataClass.PERSONAL}),
        actors=r"^system$",
    ),
)


def egress_draft(entry: EgressRecord, *, session: SessionId) -> EventDraft:
    """Build the `egress.request` event for `entry`."""
    meta = EgressMeta(
        purpose=entry.purpose, reach=entry.reach, allowed=entry.allowed, reason=entry.reason
    )
    return EventDraft(
        session=session,
        type=EGRESS_REQUEST_EVENT_TYPE,
        data_class=DataClass.PERSONAL,
        payload=EgressPayload(host=entry.host).model_dump(mode="json"),
        meta=meta.model_dump(mode="json"),
    )


@final
class LedgerEgressRecorder:
    """An `EgressRecorder` that appends each record to the Ledger as the system actor."""

    def __init__(self, writer: EventWriter, *, session: Callable[[], SessionId]) -> None:
        """Append through `writer` (bound to `system`), in the current `session()`."""
        self._writer = writer
        self._session = session

    async def record(self, entry: EgressRecord) -> None:
        """Append `entry`.

        Raises:
            LedgerError: It could not be recorded. The request is then not sent: no egress
                goes unrecorded.
        """
        await self._writer.append(egress_draft(entry, session=self._session()))
