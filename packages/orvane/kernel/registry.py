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
from orvane.kernel.errors import (
    DataClassNotAllowedError,
    EventPart,
    EventSchemaError,
    SecretDataRefusedError,
    UnknownEventTypeError,
)
from orvane.kernel.event_types import MODEL_CALL_EVENT_TYPE, Empty, ModelCall, RedactionMeta
from orvane.kernel.events import EVENT_TYPE_PATTERN, REDACTION_EVENT_TYPE, NewEvent

P_co = TypeVar("P_co", bound=BaseModel, covariant=True)

_UNEXPECTED: Final = ("unexpected",)
"""Error code for an undo record on a type that declares none."""

_NOT_CANONICAL: Final = ("not_canonical_json",)
"""Error code for values JSON cannot represent exactly, such as NaN."""


@dataclass(frozen=True, slots=True)
class EventSpec(Generic[P_co]):
    """The declared shape of one event type.

    Attributes:
        event_type: The dotted lowercase type name.
        payload: Schema of the encrypted payload.
        data_classes: The data classes events of this type may carry. Never Secret.
        meta: Schema of the plaintext metadata; `Empty` when the type has none.
        undo: Schema of the encrypted compensating action, or `None` if the type has none. An
            event of a type with an undo schema may still omit its undo.
    """

    event_type: str
    payload: type[P_co]
    data_classes: frozenset[DataClass]
    meta: type[BaseModel] = Empty
    undo: type[BaseModel] | None = None

    def __post_init__(self) -> None:
        """Reject specs that could never be stored correctly.

        Raises:
            ValueError: If the type name is malformed, no data class is allowed, or Secret is.
        """
        if re.fullmatch(EVENT_TYPE_PATTERN, self.event_type) is None:
            raise ValueError(f"event type {self.event_type!r} is not a dotted lowercase name")
        if not self.data_classes:
            raise ValueError(f"{self.event_type} must allow at least one data class")
        if DataClass.SECRET in self.data_classes:
            raise ValueError(f"{self.event_type} may not carry secret data: it is never stored")

    def parse_payload(self, payload: JsonValue) -> P_co:
        """Return `payload` as this type's payload model.

        Raises:
            EventSchemaError: If it does not match the schema.
        """
        return _parse(self.payload, payload, self.event_type, EventPart.PAYLOAD)

    def validate(self, event: NewEvent) -> None:
        """Check every part of `event` against this spec.

        Raises:
            DataClassNotAllowedError: If this type may not carry the event's data class.
            EventSchemaError: If the payload, metadata or undo does not match its schema.
        """
        if event.data_class not in self.data_classes:
            raise DataClassNotAllowedError(
                f"{self.event_type} may not carry {event.data_class.value} data"
            )
        self.parse_payload(event.payload)
        _parse(self.meta, dict(event.meta), self.event_type, EventPart.META)
        if event.undo is None:
            return
        if self.undo is None:
            raise EventSchemaError(self.event_type, EventPart.UNDO, _UNEXPECTED)
        _parse(self.undo, event.undo, self.event_type, EventPart.UNDO)


M = TypeVar("M", bound=BaseModel)


def _parse(model: type[M], value: JsonValue, event_type: str, part: EventPart) -> M:
    """Validate `value` as stored: canonical JSON, strict mode.

    The `ValidationError` quotes the input, which may be private or untrusted, so only its error
    codes are kept and it is not chained.
    """
    try:
        encoded = canonical_json(value)
    except (ValueError, TypeError):
        raise EventSchemaError(event_type, part, _NOT_CANONICAL) from None
    try:
        return model.model_validate_json(encoded, strict=True)
    except ValidationError as err:
        codes = tuple(dict.fromkeys(str(error["type"]) for error in err.errors()))
        raise EventSchemaError(event_type, part, codes) from None


REDACTION_SPEC: Final[EventSpec[Empty]] = EventSpec(
    event_type=REDACTION_EVENT_TYPE,
    payload=Empty,
    meta=RedactionMeta,
    data_classes=frozenset({DataClass.PUBLIC}),
)
"""A record that keys were shredded; written only by the kernel."""

MODEL_CALL_SPEC: Final[EventSpec[ModelCall]] = EventSpec(
    event_type=MODEL_CALL_EVENT_TYPE,
    payload=ModelCall,
    data_classes=frozenset({DataClass.PUBLIC, DataClass.PERSONAL, DataClass.SENSITIVE}),
)
"""One model request and response, recorded for replay."""

KERNEL_EVENT_SPECS: Final[tuple[EventSpec[BaseModel], ...]] = (REDACTION_SPEC, MODEL_CALL_SPEC)
"""Events the kernel writes itself; part of every registry."""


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

    def validate(self, event: NewEvent) -> None:
        """Check that the Ledger may store `event`.

        Secret data is refused first, whatever the type, so its refusal never depends on which
        specs happen to be registered.

        Raises:
            SecretDataRefusedError: For Secret data.
            UnknownEventTypeError: If the type is not registered.
            DataClassNotAllowedError: If the type may not carry the event's data class.
            EventSchemaError: If the payload, metadata or undo does not match its schema.
        """
        if event.data_class is DataClass.SECRET:
            raise SecretDataRefusedError("secret data is never stored in the ledger")
        self.spec(event.type).validate(event)
