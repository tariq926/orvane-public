"""An event's parts as the exact bytes the Ledger validates and stores.

The registry validates these bytes and the transaction encrypts the same payload and undo bytes,
so what was checked is exactly what is stored. Metadata stays a plaintext dict in the record; the
hash chain encodes it with the same canonical encoder, so it is the same bytes.
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from typing import Final

from orvane.kernel.canonical import canonical_json
from orvane.kernel.errors import InvalidEventError
from orvane.kernel.events import NewEvent

MAX_PAYLOAD_BYTES: Final = 1 << 20
"""Largest encoded payload or undo record. Bulk data belongs in files referenced by handle."""

MAX_META_BYTES: Final = 16 << 10
"""Largest encoded `meta`; metadata is structural and should be small."""


@dataclass(frozen=True, slots=True)
class EncodedEvent:
    """The canonical JSON encoding of each part of an event.

    Attributes:
        payload: Encoded payload.
        meta: Encoded metadata.
        undo: Encoded undo record, or `None` when the event has none.
    """

    payload: bytes
    meta: bytes
    undo: bytes | None


def encode_event(event: NewEvent) -> EncodedEvent:
    """Encode every part of `event` canonically, within the size limits.

    Raises:
        InvalidEventError: If a part is not canonical JSON (NaN, a lone surrogate) or too large.
            The message names the part only; the encoder's error, which can quote the content,
            is not chained.
    """
    return EncodedEvent(
        payload=_encode(event.payload, "payload", MAX_PAYLOAD_BYTES),
        meta=_encode(event.meta, "meta", MAX_META_BYTES),
        undo=None if event.undo is None else _encode(event.undo, "undo", MAX_PAYLOAD_BYTES),
    )


def _encode(value: object, part: str, limit: int) -> bytes:
    encoded: bytes | None = None
    with suppress(ValueError, TypeError):
        encoded = canonical_json(value)
    if encoded is None:
        raise InvalidEventError(f"event {part} is not canonical JSON")
    if len(encoded) > limit:
        raise InvalidEventError(f"event {part} exceeds {limit} bytes")
    return encoded
