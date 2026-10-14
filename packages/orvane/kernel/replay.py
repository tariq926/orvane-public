"""Replay: re-run a recorded session against its recorded model outputs (blueprint U1).

Every model call is recorded as a `model.call` event holding the request and the response. A
`ReplayTape` serves those responses back in order, but only while the code asks exactly the
recorded questions. The first different, extra or missing request raises `ReplayDivergenceError`,
which turns any real session into a deterministic regression test of everything around the model.
"""

from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy
from typing import Final, Self

from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter, ValidationError

from orvane.kernel.canonical import canonical_json
from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import ReplayDivergenceError, ReplayUnavailableError
from orvane.kernel.events import EventId, NewEvent, OpenedEvent, Revealed, SessionId
from orvane.kernel.ledger import Ledger

MODEL_CALL_EVENT_TYPE: Final = "model.call"

_JSON: Final = TypeAdapter[JsonValue](JsonValue)


class ModelCall(BaseModel):
    """One model request and the response it produced, as JSON."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request: JsonValue
    response: JsonValue


def model_call_event(
    *,
    session: SessionId,
    actor: str,
    call: ModelCall,
    data_class: DataClass,
    caused_by: EventId | None = None,
) -> NewEvent:
    """Build the Ledger event that records `call`.

    Args:
        session: The session the call belongs to.
        actor: The model tier that answered, for example `model:reasoner`.
        call: The request and response.
        data_class: The most sensitive class of data the call saw. Required, because it decides
            how long the record is kept and a wrong default would keep it too long.
        caused_by: The event that prompted the call.
    """
    return NewEvent(
        session=session,
        actor=actor,
        type=MODEL_CALL_EVENT_TYPE,
        data_class=data_class,
        payload=call.model_dump(mode="json"),
        caused_by=caused_by,
    )


class ReplayTape:
    """The recorded model calls of one session, served back in order."""

    def __init__(self, calls: Iterable[ModelCall]) -> None:
        """Hold `calls` in recorded order."""
        self._calls = tuple(calls)
        self._next = 0

    @classmethod
    def load(cls, ledger: Ledger, session: SessionId) -> Self:
        """Read the model calls of `session` from the Ledger.

        Raises:
            ReplayUnavailableError: If any recorded call is forgotten or malformed.
        """
        return cls.from_events(ledger.iter_events(session=session))

    @classmethod
    def from_events(cls, events: Iterable[OpenedEvent]) -> Self:
        """Build a tape from events; non-model events are skipped.

        Raises:
            ReplayUnavailableError: If any recorded call is forgotten or malformed.
        """
        calls = []
        for event in events:
            if event.record.event.type != MODEL_CALL_EVENT_TYPE:
                continue
            if not isinstance(event.content, Revealed):
                raise ReplayUnavailableError(f"model call at seq {event.record.seq} was forgotten")
            try:
                calls.append(ModelCall.model_validate(event.content.payload))
            except ValidationError:
                # Validation errors quote the decrypted payload, so they are not chained.
                raise ReplayUnavailableError(
                    f"model call at seq {event.record.seq} is malformed"
                ) from None
        return cls(calls)

    @property
    def remaining(self) -> int:
        """How many recorded calls have not been served yet."""
        return len(self._calls) - self._next

    def respond(self, request: JsonValue) -> JsonValue:
        """Return a copy of the recorded response if `request` matches the next recorded request.

        Raises:
            ReplayDivergenceError: If the request differs, is not JSON, or the tape is exhausted.
        """
        index = self._next
        if index >= len(self._calls):
            raise ReplayDivergenceError(index, "more model calls than were recorded")
        recorded = self._calls[index]
        if _canonical(request, index) != canonical_json(recorded.request):
            raise ReplayDivergenceError(index, "request differs from the recording")
        self._next += 1
        return deepcopy(recorded.response)

    def finish(self) -> None:
        """Confirm the run made every recorded call.

        Raises:
            ReplayDivergenceError: If recorded calls were never requested.
        """
        if self.remaining:
            raise ReplayDivergenceError(self._next, "fewer model calls than were recorded")


def _canonical(request: JsonValue, index: int) -> bytes:
    """Encode a live request exactly as recorded requests were encoded.

    Strict validation rejects what JSON cannot represent, such as non-string keys, which
    `canonical_json` would otherwise coerce into a false match.
    """
    try:
        return canonical_json(_JSON.validate_python(request, strict=True))
    except (ValidationError, ValueError):
        raise ReplayDivergenceError(index, "request is not canonical JSON") from None
