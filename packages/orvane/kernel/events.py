"""The event model: what callers append, what the Ledger stores, and what readers get back.

Three shapes, one per stage:

- `NewEvent`: validated input at the kernel boundary (Pydantic). Holds plaintext. An `EventDraft`
  is the same without its actor, which an `EventWriter` stamps.
- `SealedEvent` inside a `LedgerRecord`: what is stored and hashed. Payloads are ciphertext.
- `OpenedEvent`: a record plus its decrypted content, or the reason the content is gone.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Final, NewType

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints

from orvane.kernel.data_classes import DataClass

EventId = NewType("EventId", str)
"""Globally unique event identifier: `evt_` followed by 32 hex characters."""

KeyId = NewType("KeyId", str)
"""Opaque subject-key identifier: `key_` followed by 32 hex characters."""

SessionId = NewType("SessionId", str)
"""Conversation or job that an event belongs to."""

SubjectId = NewType("SubjectId", str)
"""Whatever can be forgotten as a unit: a session, a memory item, a contact."""

REDACTION_EVENT_TYPE: Final = "redaction"
"""The record that keys were shredded; reserved for the kernel by its registered spec."""

KERNEL_SUBJECT: Final = SubjectId("orvane.ledger")
"""Subject of the kernel's own records. Callers may neither write under it nor forget it."""

_ID_BYTES: Final = 16
_IDENTIFIER: Final = r"^[A-Za-z0-9_.:-]{1,128}$"
_ACTOR: Final = r"^(user|system|(model|skill|channel):[a-z0-9_.-]+|agent:mcp:[a-z0-9_.-]+)$"
_EVENT_TYPE: Final = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$"
_TAINT: Final = r"^untrusted:[a-z0-9_.-]+$"
_EVENT_ID: Final = r"^evt_[0-9a-f]{32}$"
_KEY_ID: Final = r"^key_[0-9a-f]{32}$"
EVENT_TYPE_PATTERN: Final = _EVENT_TYPE
"""Dotted lowercase event type names, such as `action.executed`."""

Identifier = Annotated[str, StringConstraints(pattern=_IDENTIFIER)]
Actor = Annotated[str, StringConstraints(pattern=_ACTOR)]
"""Who caused an event: `user`, `system`, `model:<tier>`, `skill:<name>`, `channel:<name>` or
`agent:mcp:<client>` (blueprint U1)."""
EventType = Annotated[str, StringConstraints(pattern=_EVENT_TYPE)]
TaintLabel = Annotated[str, StringConstraints(pattern=_TAINT)]
EventIdField = Annotated[str, StringConstraints(pattern=_EVENT_ID)]
KeyIdField = Annotated[str, StringConstraints(pattern=_KEY_ID)]


def is_event_id(value: str) -> bool:
    """Return whether `value` has the shape of an event id."""
    return re.fullmatch(_EVENT_ID, value) is not None


def new_event_id() -> EventId:
    """Return a fresh random event id."""
    return EventId(f"evt_{secrets.token_hex(_ID_BYTES)}")


def new_key_id() -> KeyId:
    """Return a fresh random key id. Random ids mean a shredded key's id is never reused."""
    return KeyId(f"key_{secrets.token_hex(_ID_BYTES)}")


class _EventContent(BaseModel):
    """The fields shared by `EventDraft` and `NewEvent`; documented on `EventDraft`."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    session: Identifier
    type: EventType
    data_class: DataClass
    payload: JsonValue
    meta: dict[str, JsonValue] = Field(default_factory=dict)
    caused_by: EventIdField | None = None
    taint: Annotated[frozenset[TaintLabel], Field(strict=False)] = frozenset()
    undo: JsonValue = None
    subject: Identifier | None = None

    @property
    def effective_subject(self) -> SubjectId:
        """The subject whose key encrypts this event."""
        return SubjectId(self.subject if self.subject is not None else self.session)


class EventDraft(_EventContent):
    """An event without an author, for components that append through an `EventWriter`.

    The writer stamps the actor it is bound to, so a component cannot attribute an event to anyone
    else (ADR 0005).

    `payload` and `undo` are encrypted. `meta` is stored in plaintext and covered by the hash, so
    it must hold only structural facts (tool name, risk tier, counts), never user content.

    Attributes:
        session: The session this event belongs to.
        type: Dotted lowercase event type, such as `action.executed`.
        data_class: Sensitivity of the payload; decides key lifetime.
        payload: The private content of the event.
        meta: Plaintext structural metadata.
        caused_by: The event that led to this one, if any.
        taint: Untrusted sources that influenced this event.
        undo: The compensating action, for events that can be undone.
        subject: What the payload is forgotten with; `None` means the session.
    """

    def attributed_to(self, actor: str) -> NewEvent:
        """Return this draft as an event caused by `actor`.

        Raises:
            pydantic.ValidationError: If `actor` is not a valid actor.
        """
        return NewEvent.model_validate({**dict(self), "actor": actor})


class NewEvent(_EventContent):
    """An event offered to the Ledger, validated before anything is written.

    Attributes:
        actor: Who caused the event: `user`, `system`, `model:<tier>`, `skill:<name>`,
            `channel:<name>` or `agent:mcp:<client>`. Every other field is described on
            `EventDraft`.
    """

    actor: Actor


@dataclass(frozen=True, slots=True)
class SealedEvent:
    """The stored form of an event: everything the hash covers except its chain position."""

    id: EventId
    ts_us: int
    session: SessionId
    actor: str
    type: str
    data_class: DataClass
    key_id: KeyId
    payload_ct: bytes
    undo_ct: bytes | None
    meta: Mapping[str, JsonValue]
    caused_by: EventId | None
    taint: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LedgerRecord:
    """A sealed event at its position in the hash chain."""

    seq: int
    event: SealedEvent
    prev_hash: str
    hash: str


@dataclass(frozen=True, slots=True)
class Revealed:
    """Decrypted content of an event."""

    payload: JsonValue
    undo: JsonValue


class ForgetReason(StrEnum):
    """Why an event's content can no longer be read."""

    SHREDDED = "shredded"
    EXPIRED = "expired"


@dataclass(frozen=True, slots=True)
class Forgotten:
    """The content of an event is gone; the record and chain remain."""

    reason: ForgetReason


@dataclass(frozen=True, slots=True)
class OpenedEvent:
    """A record together with what can still be read of it."""

    record: LedgerRecord
    content: Revealed | Forgotten
