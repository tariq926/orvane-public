"""The event type registry: the only event shapes the Ledger accepts (ADR 0004).

Each layer declares the events it owns as `EventSpec`s; an `EventRegistry` combines them with the
kernel's own and is given to the Ledger, which validates every append before writing. Unknown
types are refused, so an event shape exists only if someone declared it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final, Generic, TypeAlias, TypeVar

from pydantic import BaseModel, JsonValue, PydanticUserError, ValidationError

from orvane.kernel.canonical import canonical_json, decode_json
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
from orvane.kernel.structural import VALIDATOR_LOCATION_PREFIX, free_text_location

P_co = TypeVar("P_co", bound=BaseModel, covariant=True)
M_co = TypeVar("M_co", bound=BaseModel, covariant=True)
M = TypeVar("M", bound=BaseModel)

_UNEXPECTED: Final = ("unexpected",)
"""Error code for an undo record on a type that declares none."""

_NOT_CANONICAL: Final = ("not_canonical_json",)
"""Error code for values JSON cannot represent exactly, such as NaN."""

_VALIDATOR_FAILED: Final = ("validator_failed",)
"""Error code for a schema validator that raised something other than a validation error."""

_REWRITTEN: Final = ("rewritten_by_schema",)
"""Error code for a schema that accepted a value only by changing it."""


@dataclass(frozen=True, slots=True)
class EventSpec(Generic[P_co, M_co]):
    """The declared shape of one event type.

    Attributes:
        event_type: The dotted lowercase type name.
        payload: Schema of the encrypted payload.
        data_classes: The data classes events of this type may carry. Never Secret.
        meta: Schema of the plaintext metadata; `Empty` when the type has none. Required, so
            every type states what it leaves unencrypted. It may accept only structure, never
            free text, because metadata can never be shredded.
        undo: Schema of the encrypted compensating action, or `None` if the type has none. An
            event of a type with an undo schema may still omit its undo.
        actors: Regular expression the whole actor must match, or `None` to allow any actor.
            Catches events attributed to the wrong source, such as model output recorded by a
            skill. Against forgery it relies on components appending through an `EventWriter`
            bound to their principal (ADR 0005).
        reserved: Whether only the kernel may write this type, through `append_reserved`.
    """

    event_type: str
    payload: type[P_co]
    data_classes: frozenset[DataClass]
    meta: type[M_co]
    undo: type[BaseModel] | None = None
    actors: str | None = None
    reserved: bool = False

    def __post_init__(self) -> None:
        """Reject specs that could never be stored correctly.

        Raises:
            ValueError: If the type name or actor pattern is malformed, no data class is allowed,
                Secret is, or the metadata schema is incomplete or could hold free text.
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
            except re.error as err:
                raise ValueError(f"{self.event_type} actor pattern is not valid") from err
        try:
            location = free_text_location(self.meta)
        except PydanticUserError as err:
            raise ValueError(f"{self.event_type} meta schema is not fully defined") from err
        if location is None:
            return
        if location.startswith(VALIDATOR_LOCATION_PREFIX):
            raise ValueError(
                f"{self.event_type} meta uses a validator of kind "
                f"{location.removeprefix(VALIDATOR_LOCATION_PREFIX)}, which can accept values "
                "without checking them; meta is never encrypted"
            )
        raise ValueError(
            f"{self.event_type} meta could hold free text at {location}; "
            "constrain it with an anchored pattern or a closed set, since meta is never encrypted"
        )

    def parse_payload(self, payload: JsonValue) -> P_co:
        """Return `payload`, as read back from the Ledger, as this type's payload model.

        Raises:
            EventSchemaError: If it does not match the schema.
        """
        return _parse_stored(self.payload, payload, self.event_type, EventPart.PAYLOAD)

    def parse_meta(self, meta: Mapping[str, JsonValue]) -> M_co:
        """Return `meta`, as read back from the Ledger, as this type's metadata model.

        Raises:
            EventSchemaError: If it does not match the schema.
        """
        return _parse_stored(self.meta, dict(meta), self.event_type, EventPart.META)


def _parse_stored(model: type[M], value: JsonValue, event_type: str, part: EventPart) -> M:
    """Validate a part read back from the Ledger, encoding it exactly as the Ledger stores it."""
    encoded: bytes | None = None
    with suppress(ValueError, TypeError):
        encoded = canonical_json(value)
    if encoded is None:
        raise EventSchemaError(event_type, part, _NOT_CANONICAL)
    return _parse(model, encoded, event_type, part)


def _parse(model: type[M], encoded: bytes, event_type: str, part: EventPart) -> M:
    """Validate encoded JSON exactly as the Ledger stores it, in strict mode.

    Validation errors quote their input, which may be private or untrusted, so only error codes
    are kept, and the refusal is raised outside the `except` blocks so that it chains nothing.
    """
    try:
        return model.model_validate_json(encoded, strict=True)
    except ValidationError as err:
        codes = tuple(dict.fromkeys(str(error["type"]) for error in err.errors()))
    except Exception:  # noqa: BLE001
        # Pydantic converts only ValueError and AssertionError raised inside a schema's own
        # validators; anything else may quote the content, and the event is refused all the same.
        codes = _VALIDATOR_FAILED
    raise EventSchemaError(event_type, part, codes)


def _check_part(model: type[BaseModel], encoded: bytes, event_type: str, part: EventPart) -> None:
    """Validate a part and require that the schema accepted it unchanged.

    The Ledger stores what was offered, not what the schema produced, so a schema that drops,
    rewrites or ignores input (a before-validator, `extra="ignore"`) would let unvalidated values
    through. Such events are refused instead.
    """
    parsed = _parse(model, encoded, event_type, part)
    try:
        dumped = parsed.model_dump(mode="json", by_alias=True, exclude_unset=True)
    except Exception:  # noqa: BLE001
        # A custom serializer failed; its error may quote the content, so it is not chained.
        serialized = False
    else:
        serialized = True
    if not serialized:
        raise EventSchemaError(event_type, part, _VALIDATOR_FAILED)
    if not _same_json(dumped, decode_json(encoded)):
        raise EventSchemaError(event_type, part, _REWRITTEN)


def _same_json(left: object, right: object) -> bool:
    """Compare JSON values like `==`, except that booleans never equal numbers.

    A whole number given for a float field dumps as a float and still counts as unchanged, but a
    schema that turned `true` into `1` has changed the value.
    """
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same_json(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(_same_json, left, right))
    numbers = isinstance(left, int | float) and isinstance(right, int | float)
    return (numbers or type(left) is type(right)) and left == right


REDACTION_SPEC: Final[EventSpec[Empty, RedactionMeta]] = EventSpec(
    event_type=REDACTION_EVENT_TYPE,
    payload=Empty,
    meta=RedactionMeta,
    data_classes=frozenset({DataClass.PUBLIC}),
    reserved=True,
)
"""A record that keys were shredded. Reserved, so callers cannot forge deletion records."""

MODEL_CALL_SPEC: Final[EventSpec[ModelCall, Empty]] = EventSpec(
    event_type=MODEL_CALL_EVENT_TYPE,
    payload=ModelCall,
    meta=Empty,
    data_classes=frozenset({DataClass.PUBLIC, DataClass.PERSONAL, DataClass.SENSITIVE}),
    actors=r"model:[a-z0-9_.-]+",
)
"""One model request and response, recorded for replay. Attributed only to model tiers, because
replay feeds recorded responses back to the planner as model output."""

AnyEventSpec: TypeAlias = EventSpec[BaseModel, BaseModel]
"""A spec of any event type, as the registry holds them."""

KERNEL_EVENT_SPECS: Final[tuple[AnyEventSpec, ...]] = (REDACTION_SPEC, MODEL_CALL_SPEC)
"""Events defined by the kernel; part of every registry."""


class EventRegistry:
    """Every event type the Ledger may store, and how each must look."""

    def __init__(self, specs: Iterable[AnyEventSpec] = ()) -> None:
        """Combine `specs` with the kernel's own.

        Raises:
            ValueError: If two specs declare the same type, including a kernel type.
        """
        by_type: dict[str, AnyEventSpec] = {}
        for spec in (*KERNEL_EVENT_SPECS, *specs):
            if spec.event_type in by_type:
                raise ValueError(f"event type {spec.event_type} is registered twice")
            by_type[spec.event_type] = spec
        self._specs: Mapping[str, AnyEventSpec] = MappingProxyType(by_type)

    @property
    def types(self) -> frozenset[str]:
        """Every registered event type."""
        return frozenset(self._specs)

    def spec(self, event_type: str) -> AnyEventSpec:
        """Return the spec of `event_type`.

        Raises:
            UnknownEventTypeError: If it is not registered.
        """
        spec = self._specs.get(event_type)
        if spec is None:
            raise UnknownEventTypeError(f"event type {event_type} is not registered")
        return spec

    def spec_for(self, event: NewEvent) -> AnyEventSpec:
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
            The event's parts encoded exactly as validated. Encrypt these payload and undo bytes;
            the stored `meta` dict encodes canonically to the validated `meta` bytes.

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
        _check_part(spec.payload, encoded.payload, spec.event_type, EventPart.PAYLOAD)
        _check_part(spec.meta, encoded.meta, spec.event_type, EventPart.META)
        if encoded.undo is not None:
            if spec.undo is None:
                raise EventSchemaError(spec.event_type, EventPart.UNDO, _UNEXPECTED)
            _check_part(spec.undo, encoded.undo, spec.event_type, EventPart.UNDO)
        return encoded
