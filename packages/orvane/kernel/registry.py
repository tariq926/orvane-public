"""The event type registry: the only event shapes the Ledger accepts (ADR 0004).

Each layer declares the events it owns as `EventSpec`s; an `EventRegistry` combines them with the
kernel's own and is given to the Ledger, which validates every append before writing. Unknown
types are refused, so an event shape exists only if someone declared it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Generic, TypeVar

from pydantic import BaseModel, JsonValue, ValidationError

from orvane.kernel.canonical import canonical_json
from orvane.kernel.data_classes import DataClass
from orvane.kernel.encoded import EncodedEvent, encode_event
from orvane.kernel.errors import (
    ActorNotAllowedError,
    DataClassNotAllowedError,
    EventPart,
    EventSchemaError,
    SecretDataRefusedError,
    UnknownEventTypeError,
)
from orvane.kernel.event_types import MODEL_CALL_EVENT_TYPE, Empty, ModelCall, RedactionMeta
from orvane.kernel.events import EVENT_TYPE_PATTERN, REDACTION_EVENT_TYPE, NewEvent
from orvane.kernel.structural import free_text_location

P_co = TypeVar("P_co", bound=BaseModel, covariant=True)
M = TypeVar("M", bound=BaseModel)

_UNEXPECTED: Final = ("unexpected",)
"""Error code for an undo record on a type that declares none."""

_NOT_CANONICAL: Final = ("not_canonical_json",)
"""Error code for values JSON cannot represent exactly, such as NaN."""

_VALIDATOR_FAILED: Final = ("validator_failed",)
"""Error code for a schema validator that raised something other than a validation error."""


@dataclass(frozen=True, slots=True)
class EventSpec(Generic[P_co]):
    """The declared shape of one event type.

    Attributes:
        event_type: The dotted lowercase type name.
        payload: Schema of the encrypted payload.
        data_classes: The data classes events of this type may carry. Never Secret.
        meta: Schema of the plaintext metadata; `Empty` when the type has none. It may accept
            only structure, never free text, because metadata can never be shredded.
        undo: Schema of the encrypted compensating action, or `None` if the type has none. An
            event of a type with an undo schema may still omit its undo.
        actors: Regular expression the whole actor must match, or `None` to allow any actor.
            Stops components from writing events that others trust as coming from a given
            source, such as model output.
        reserved: Whether only the kernel may write this type, through `append_reserved`.
    """

    event_type: str
    payload: type[P_co]
    data_classes: frozenset[DataClass]
    meta: type[BaseModel] = Empty
    undo: type[BaseModel] | None = None
    actors: str | None = None
    reserved: bool = False

    def __post_init__(self) -> None:
        """Reject specs that could never be stored correctly.

        Raises:
            ValueError: If the type name or actor pattern is malformed, no data class is allowed,
                Secret is, or the metadata schema could hold free text.
        """
        if re.fullmatch(EVENT_TYPE_PATTERN, self.event_type) is None:
            raise ValueError(f"event type {self.event_type!r} is not a dotted lowercase name")
        if not self.data_classes:
            raise ValueError(f"{self.event_type} must allow at least one data class")
        if DataClass.SECRET in self.data_classes:
            raise ValueError(f"{self.event_type} may not carry secret data: it is never stored")
        if self.actors is not None:
            try:
                re.compile(self.actors)
            except re.error:
                raise ValueError(f"{self.event_type} actor pattern is not valid") from None
        location = free_text_location(self.meta)
        if location is not None:
            raise ValueError(
                f"{self.event_type} meta could hold free text at {location}; "
                "constrain it with a pattern or a closed set, since meta is never encrypted"
            )

    def parse_payload(self, payload: JsonValue) -> P_co:
        """Return `payload`, as read back from the Ledger, as this type's payload model.

        Raises:
            EventSchemaError: If it does not match the schema.
        """
        try:
            encoded = canonical_json(payload)
        except (ValueError, TypeError):
            raise EventSchemaError(self.event_type, EventPart.PAYLOAD, _NOT_CANONICAL) from None
        return _parse(self.payload, encoded, self.event_type, EventPart.PAYLOAD)


def _parse(model: type[M], encoded: bytes, event_type: str, part: EventPart) -> M:
    """Validate encoded JSON exactly as the Ledger stores it, in strict mode.

    Validation errors quote their input, which may be private or untrusted, so only error codes
    are kept and nothing is chained.
    """
    try:
        return model.model_validate_json(encoded, strict=True)
    except ValidationError as err:
        codes = tuple(dict.fromkeys(str(error["type"]) for error in err.errors()))
        raise EventSchemaError(event_type, part, codes) from None
    except Exception:  # noqa: BLE001
        # Pydantic passes on anything but ValueError raised inside a schema's own validators, and
        # such an exception may quote the content; the event is refused all the same.
        raise EventSchemaError(event_type, part, _VALIDATOR_FAILED) from None


REDACTION_SPEC: Final[EventSpec[Empty]] = EventSpec(
    event_type=REDACTION_EVENT_TYPE,
    payload=Empty,
    meta=RedactionMeta,
    data_classes=frozenset({DataClass.PUBLIC}),
    reserved=True,
)
"""A record that keys were shredded. Reserved, so callers cannot forge deletion records."""

MODEL_CALL_SPEC: Final[EventSpec[ModelCall]] = EventSpec(
    event_type=MODEL_CALL_EVENT_TYPE,
    payload=ModelCall,
    data_classes=frozenset({DataClass.PUBLIC, DataClass.PERSONAL, DataClass.SENSITIVE}),
    actors=r"model:[a-z0-9_.-]+",
)
"""One model request and response, recorded for replay. Only model tiers may write it, because
replay feeds recorded responses back to the planner as model output."""

KERNEL_EVENT_SPECS: Final[tuple[EventSpec[BaseModel], ...]] = (REDACTION_SPEC, MODEL_CALL_SPEC)
"""Events defined by the kernel; part of every registry."""


class EventRegistry:
    """Every event type the Ledger may store, and how each must look."""

    def __init__(self, specs: Iterable[EventSpec[BaseModel]] = ()) -> None:
        """Combine `specs` with the kernel's own.

        Raises:
            ValueError: If two specs declare the same type, including a kernel type.
        """
        by_type: dict[str, EventSpec[BaseModel]] = {}
        for spec in (*KERNEL_EVENT_SPECS, *specs):
            if spec.event_type in by_type:
                raise ValueError(f"event type {spec.event_type} is registered twice")
            by_type[spec.event_type] = spec
        self._specs: Mapping[str, EventSpec[BaseModel]] = MappingProxyType(by_type)

    @property
    def types(self) -> frozenset[str]:
        """Every registered event type."""
        return frozenset(self._specs)

    def spec(self, event_type: str) -> EventSpec[BaseModel]:
        """Return the spec of `event_type`.

        Raises:
            UnknownEventTypeError: If it is not registered.
        """
        try:
            return self._specs[event_type]
        except KeyError:
            raise UnknownEventTypeError(f"event type {event_type} is not registered") from None

    def spec_for(self, event: NewEvent) -> EventSpec[BaseModel]:
        """Return the spec of `event`'s type, refusing Secret data first.

        Secret data is refused whatever the type, so its refusal never depends on which specs
        happen to be registered.

        Raises:
            SecretDataRefusedError: For Secret data.
            UnknownEventTypeError: If the type is not registered.
        """
        if event.data_class is DataClass.SECRET:
            raise SecretDataRefusedError("secret data is never stored in the ledger")
        return self.spec(event.type)

    def validate(self, event: NewEvent) -> EncodedEvent:
        """Check that the Ledger may store `event`, and encode it as it would be stored.

        Cheap checks run first, and the size limits before any schema is parsed.

        Returns:
            The event's parts encoded exactly as validated; store these bytes and no others.

        Raises:
            SecretDataRefusedError: For Secret data.
            UnknownEventTypeError: If the type is not registered.
            ActorNotAllowedError: If the type may not be written by the event's actor.
            DataClassNotAllowedError: If the type may not carry the event's data class.
            InvalidEventError: If a part is not canonical JSON or is too large.
            EventSchemaError: If the payload, metadata or undo does not match its schema.
        """
        spec = self.spec_for(event)
        if spec.actors is not None and re.fullmatch(spec.actors, event.actor) is None:
            raise ActorNotAllowedError(f"{spec.event_type} may not be written by this actor")
        if event.data_class not in spec.data_classes:
            raise DataClassNotAllowedError(
                f"{spec.event_type} may not carry {event.data_class.value} data"
            )
        encoded = encode_event(event)
        _parse(spec.payload, encoded.payload, spec.event_type, EventPart.PAYLOAD)
        _parse(spec.meta, encoded.meta, spec.event_type, EventPart.META)
        if encoded.undo is not None:
            if spec.undo is None:
                raise EventSchemaError(spec.event_type, EventPart.UNDO, _UNEXPECTED)
            _parse(spec.undo, encoded.undo, spec.event_type, EventPart.UNDO)
        return encoded
