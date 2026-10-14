"""One atomic write to the Ledger: encrypt, link into the chain, store.

A `WriteTransaction` exists only inside `Ledger._write()`, which holds the lock and an open SQLite
transaction. Everything done through it commits together or not at all, which is what lets the
shredder destroy keys and record the redaction atomically.
"""

from __future__ import annotations

import sqlite3

from orvane.kernel import store
from orvane.kernel.crypto import Purpose, SecretKey, associated_data, seal
from orvane.kernel.errors import ReservedEventTypeError, ReservedSubjectError
from orvane.kernel.events import (
    KERNEL_SUBJECT,
    REDACTION_EVENT_TYPE,
    EventId,
    KeyId,
    LedgerRecord,
    NewEvent,
    SealedEvent,
    SessionId,
    new_event_id,
)
from orvane.kernel.hashchain import link
from orvane.kernel.keys import SubjectKeyStore
from orvane.kernel.registry import EventRegistry


class WriteTransaction:
    """Appends events within one open database transaction."""

    def __init__(
        self,
        db: sqlite3.Connection,
        keys: SubjectKeyStore,
        registry: EventRegistry,
        now_us: int,
    ) -> None:
        """Bind to an open transaction.

        Args:
            db: Connection with a transaction already begun by the caller.
            keys: Subject keys on the same connection.
            registry: The event shapes this Ledger accepts.
            now_us: The time every event in this transaction is stamped with.
        """
        self._db = db
        self._keys = keys
        self._registry = registry
        self._now_us = now_us
        self._last_seq: int | None = None
        self._redacted = False

    @property
    def last_seq(self) -> int | None:
        """Sequence number of the last event appended in this transaction, if any."""
        return self._last_seq

    @property
    def redacted(self) -> bool:
        """Whether this transaction recorded a `redaction`, meaning keys were shredded."""
        return self._redacted

    @property
    def keys(self) -> SubjectKeyStore:
        """Subject keys, on the same connection and transaction."""
        return self._keys

    @property
    def now_us(self) -> int:
        """The time every event in this transaction is stamped with."""
        return self._now_us

    def append(self, event: NewEvent) -> LedgerRecord:
        """Append a caller-supplied event.

        Raises:
            SecretDataRefusedError: For Secret data, before anything else is checked.
            UnknownEventTypeError: If the type is not registered.
            ReservedEventTypeError: If the type is reserved for the kernel.
            ReservedSubjectError: If the event would be encrypted under the kernel's subject.
            InvalidEventError: If the event does not match its registered spec, or a part is too
                large.
        """
        if self._registry.spec_for(event).reserved:
            raise ReservedEventTypeError(f"event type {event.type} is reserved for the kernel")
        if event.effective_subject == KERNEL_SUBJECT:
            raise ReservedSubjectError("the kernel subject is reserved")
        return self._append(event)

    def append_reserved(self, event: NewEvent) -> LedgerRecord:
        """Append a kernel-only event, such as a redaction record.

        Raises:
            SecretDataRefusedError: For Secret data, before anything else is checked.
            UnknownEventTypeError: If the type is not registered.
            ValueError: If the type is not reserved; ordinary events must use `append`.
            InvalidEventError: If the event does not match its registered spec.
        """
        if not self._registry.spec_for(event).reserved:
            raise ValueError(f"event type {event.type} is not reserved")
        record = self._append(event)
        if event.type == REDACTION_EVENT_TYPE:
            self._redacted = True
        return record

    def _append(self, event: NewEvent) -> LedgerRecord:
        encoded = self._registry.validate(event)
        key_id, key = self._keys.key_for_write(
            event.effective_subject, event.data_class, self._now_us
        )
        event_id = new_event_id()
        sealed = SealedEvent(
            id=event_id,
            ts_us=self._now_us,
            session=SessionId(event.session),
            actor=event.actor,
            type=event.type,
            data_class=event.data_class,
            key_id=key_id,
            payload_ct=_seal(key, encoded.payload, Purpose.EVENT_PAYLOAD, event_id, key_id),
            undo_ct=None
            if encoded.undo is None
            else _seal(key, encoded.undo, Purpose.EVENT_UNDO, event_id, key_id),
            meta=dict(event.meta),
            caused_by=None if event.caused_by is None else EventId(event.caused_by),
            taint=tuple(sorted(event.taint)),
        )
        seq, prev_hash = store.head(self._db)
        record = link(seq + 1, sealed, prev_hash)
        store.insert(self._db, record)
        self._last_seq = record.seq
        return record


def _seal(
    key: SecretKey, plaintext: bytes, purpose: Purpose, event_id: EventId, key_id: KeyId
) -> bytes:
    return seal(key, plaintext, associated_data(purpose, event_id, key_id))
