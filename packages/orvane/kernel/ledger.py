"""The Ledger: Orvane's append-only, encrypted, hash-chained event log (blueprint U1).

This module is the facade the rest of Orvane uses. It owns the database connection, serializes
access with a lock, and wraps every write in one SQLite transaction. The Ledger is synchronous and
thread-safe; async callers run it through `asyncio.to_thread` so the event loop never blocks.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import TracebackType
from typing import ClassVar, Self

from pydantic import JsonValue

from orvane.common.clock import Clock, to_epoch_us
from orvane.common.log import get_logger
from orvane.kernel import shred, store
from orvane.kernel.canonical import decode_json
from orvane.kernel.crypto import Purpose, SecretKey, associated_data, unseal
from orvane.kernel.data_classes import RetentionPolicy
from orvane.kernel.errors import AuthenticationFailedError, LedgerClosedError, LedgerCorruptError
from orvane.kernel.events import (
    EventId,
    ForgetReason,
    Forgotten,
    LedgerRecord,
    NewEvent,
    OpenedEvent,
    Revealed,
    SessionId,
    SubjectId,
)
from orvane.kernel.hashchain import ChainVerifier, VerificationReport
from orvane.kernel.keychain import MasterKeySource
from orvane.kernel.keys import SubjectKeyStore, ensure_master_key_matches
from orvane.kernel.schema import open_database
from orvane.kernel.shred import RedactionReceipt
from orvane.kernel.transaction import MAX_META_BYTES, MAX_PAYLOAD_BYTES, WriteTransaction

_log = get_logger(__name__)


class Ledger:
    """Append-only event log with per-subject encryption and crypto-shredding.

    Create instances with `Ledger.open`. Use as a context manager, or call `close()`.
    """

    PAGE_SIZE: ClassVar[int] = 256
    MAX_PAYLOAD_BYTES: ClassVar[int] = MAX_PAYLOAD_BYTES
    MAX_META_BYTES: ClassVar[int] = MAX_META_BYTES

    def __init__(
        self,
        connection: sqlite3.Connection,
        master: SecretKey,
        clock: Clock,
        retention: RetentionPolicy,
    ) -> None:
        """Wrap an already opened and migrated database. Prefer `Ledger.open`."""
        self._db: sqlite3.Connection | None = connection
        self._clock = clock
        self._keys = SubjectKeyStore(connection, master, retention)
        self._lock = threading.Lock()

    @classmethod
    def open(
        cls,
        path: Path,
        *,
        master_keys: MasterKeySource,
        clock: Clock,
        retention: RetentionPolicy | None = None,
    ) -> Self:
        """Open or create the Ledger at `path`, then enforce retention.

        Args:
            path: The database file. Its directory is created private to the user if missing.
            master_keys: Where the master key comes from (the OS keychain in production).
            clock: Source of time for timestamps, rotation and expiry.
            retention: Lifetimes per data class; defaults to the blueprint's.

        Raises:
            LedgerError: If the database cannot be opened safely, belongs to another master key,
                or uses a newer schema.
            KeychainUnavailableError: If the master key cannot be loaded.
        """
        master = master_keys.load_or_create()
        connection = open_database(path)
        try:
            ledger = cls(connection, master, clock, retention or RetentionPolicy())
            with ledger._write() as txn:
                ensure_master_key_matches(connection, master)
                shred.enforce_retention(txn)
        except BaseException:
            connection.close()
            raise
        _log.info("ledger.opened")
        return ledger

    def append(self, event: NewEvent) -> LedgerRecord:
        """Encrypt, chain and durably store `event`.

        Returns:
            The stored record (ciphertext only).

        Raises:
            SecretDataRefusedError: For Secret data.
            ReservedEventTypeError: For kernel-only event types.
            InvalidEventError: For oversized or non-canonical content.
            LedgerClosedError: After `close()`.
        """
        with self._write() as txn:
            return txn.append(event)

    def get(self, event_id: EventId) -> OpenedEvent:
        """Return one event with its content revealed or marked forgotten.

        Raises:
            UnknownEventError: If no event has this id.
            LedgerCorruptError: If the event cannot be decoded or authenticated.
        """
        with self._read() as db:
            return self._open_record(store.fetch_by_id(db, event_id))

    def iter_events(
        self, *, session: SessionId | None = None, after_seq: int = 0
    ) -> Iterator[OpenedEvent]:
        """Yield events in sequence order, optionally for one session or after a position.

        Events are fetched in pages; the lock is released between pages so writers are never
        blocked for the length of a scan.
        """
        while True:
            with self._read() as db:
                page = store.fetch_page(
                    db, after_seq=after_seq, session=session, limit=self.PAGE_SIZE
                )
                opened = [self._open_record(record) for record in page]
            yield from opened
            if len(page) < self.PAGE_SIZE:
                return
            after_seq = page[-1].seq

    def verify(self) -> VerificationReport:
        """Check the whole hash chain. Needs no keys, so it also covers forgotten events.

        Raises:
            LedgerTamperedError: At the first record that breaks the chain.
        """
        verifier, after_seq = ChainVerifier(), 0
        while True:
            with self._read() as db:
                page = store.fetch_page(db, after_seq=after_seq, session=None, limit=self.PAGE_SIZE)
            for record in page:
                verifier.check(record)
            if len(page) < self.PAGE_SIZE:
                return verifier.report()
            after_seq = page[-1].seq

    def forget_subject(
        self, subject: SubjectId, *, session: SessionId, actor: str
    ) -> RedactionReceipt:
        """Make every payload of `subject` permanently unreadable and record that it happened.

        Args:
            subject: What to forget (a session id, memory item, contact...).
            session: The session in which forgetting was requested.
            actor: Who requested it, for example `user`.
        """
        with self._write() as txn:
            receipt = shred.forget_subject(txn, subject, session=session, actor=actor)
        self._after_shred(receipt)
        return receipt

    def enforce_retention(self) -> RedactionReceipt:
        """Shred keys whose data-class lifetime has ended. Safe to call at any time."""
        with self._write() as txn:
            receipt = shred.enforce_retention(txn)
        self._after_shred(receipt)
        return receipt

    def close(self) -> None:
        """Close the database. Idempotent."""
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def __enter__(self) -> Self:
        """Return the open Ledger."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the Ledger."""
        self.close()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            yield self._require_open()

    @contextmanager
    def _write(self) -> Iterator[WriteTransaction]:
        with self._lock:
            db = self._require_open()
            db.execute("BEGIN IMMEDIATE")
            try:
                yield WriteTransaction(db, self._keys, to_epoch_us(self._clock.now()))
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def _require_open(self) -> sqlite3.Connection:
        if self._db is None:
            raise LedgerClosedError("the ledger is closed")
        return self._db

    def _open_record(self, record: LedgerRecord) -> OpenedEvent:
        event = record.event
        key = self._keys.lookup(event.key_id, to_epoch_us(self._clock.now()))
        if isinstance(key, ForgetReason):
            return OpenedEvent(record=record, content=Forgotten(key))
        payload = self._decrypt(key, record, event.payload_ct, Purpose.EVENT_PAYLOAD)
        undo = (
            None
            if event.undo_ct is None
            else self._decrypt(key, record, event.undo_ct, Purpose.EVENT_UNDO)
        )
        return OpenedEvent(record=record, content=Revealed(payload=payload, undo=undo))

    @staticmethod
    def _decrypt(
        key: SecretKey, record: LedgerRecord, sealed: bytes, purpose: Purpose
    ) -> JsonValue:
        ad = associated_data(purpose, record.event.id, record.event.key_id)
        try:
            return decode_json(unseal(key, sealed, ad))
        except (AuthenticationFailedError, ValueError) as err:
            raise LedgerCorruptError(f"event at seq {record.seq} cannot be decrypted") from err

    def _after_shred(self, receipt: RedactionReceipt) -> None:
        if not receipt.key_ids:
            return
        with self._read() as db:
            busy, _, _ = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        _log.info("ledger.redaction", keys_shredded=len(receipt.key_ids), wal_truncated=not busy)
