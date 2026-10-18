"""The Cloud Router's meter: requests, tokens and cost per day, kept in the Ledger (4.7).

Each cloud call appends `cloud.call`, whose metadata (plaintext, so a forget never shreds it)
holds the route, the tokens and the cost. The day's count is rebuilt from the Ledger at start, so
neither a restart nor a forget resets the daily cap.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Annotated, Final, final

from pydantic import BaseModel, ConfigDict, Field

from orvane.cloud_router.gemini import Usage
from orvane.cloud_router.settings import CloudSettings
from orvane.glassbox.egress_gate import Purpose
from orvane.kernel.data_classes import DataClass
from orvane.kernel.event_types import Empty
from orvane.kernel.events import EventDraft, SessionId
from orvane.kernel.ledger import Ledger
from orvane.kernel.registry import EventSpec
from orvane.kernel.writer import EventWriter

CLOUD_CALL_EVENT_TYPE: Final = "cloud.call"
_MILLION: Final = 1_000_000


class CloudCallMeta(BaseModel):
    """Plaintext metadata of `cloud.call`: structure and counts only."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    provider: Annotated[str, Field(pattern=r"^[a-z]{1,16}$")]
    model: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/:-]{0,199}$")]
    route: Purpose
    input_tokens: Annotated[int, Field(ge=0)]
    output_tokens: Annotated[int, Field(ge=0)]
    cost_minor: Annotated[int, Field(ge=0)]


CLOUD_EVENT_SPECS: Final = (
    EventSpec(
        event_type=CLOUD_CALL_EVENT_TYPE,
        payload=Empty,
        meta=CloudCallMeta,
        data_classes=frozenset({DataClass.PUBLIC}),
        actors=r"^system$",
    ),
)


@final
class CloudMeter:
    """Counts cloud calls per UTC day, from the Ledger and as they happen."""

    def __init__(
        self,
        ledger: Ledger,
        writer: EventWriter,
        settings: CloudSettings,
        *,
        session: Callable[[], SessionId],
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """Rebuild today's count from `ledger`; append new calls through `writer`."""
        self._writer = writer
        self._settings = settings
        self._session = session
        self._clock = clock or (lambda: datetime.now(tz=UTC))
        self._per_day: dict[date, int] = {}
        for opened in ledger.iter_events():
            sealed = opened.record.event
            if sealed.type == CLOUD_CALL_EVENT_TYPE:
                day = datetime.fromtimestamp(sealed.ts_us / 1_000_000, tz=UTC).date()
                self._per_day[day] = self._per_day.get(day, 0) + 1

    def requests_today(self) -> int:
        """How many cloud calls were made today (UTC)."""
        return self._per_day.get(self._today(), 0)

    def allows(self) -> bool:
        """Whether today's calls are still under the cap."""
        return self.requests_today() < self._settings.daily_request_cap

    async def record(self, usage: Usage, *, route: Purpose) -> None:
        """Append a `cloud.call` for `usage` on `route`, and count it."""
        cost = (
            usage.input_tokens * self._settings.price_per_million_input_minor
            + usage.output_tokens * self._settings.price_per_million_output_minor
        ) // _MILLION
        meta = CloudCallMeta(
            provider=self._settings.provider,
            model=self._settings.model,
            route=route,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_minor=cost,
        )
        await self._writer.append(
            EventDraft(
                session=self._session(),
                type=CLOUD_CALL_EVENT_TYPE,
                data_class=DataClass.PUBLIC,
                payload={},
                meta=meta.model_dump(mode="json"),
            )
        )
        today = self._today()
        self._per_day[today] = self._per_day.get(today, 0) + 1

    def _today(self) -> date:
        return self._clock().astimezone(UTC).date()
