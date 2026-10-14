"""The Ledger: Orvane's append-only, encrypted, hash-chained event log (blueprint U1).

This module is the facade the rest of Orvane uses. It owns the database connection, serializes
access with a lock, and wraps every write in one SQLite transaction. The Ledger is synchronous and
thread-safe; async callers run it through `asyncio.to_thread` so the event loop never blocks.

Time only moves forward inside the Ledger: the effective time is the later of the clock and the
newest moment the Ledger has already seen. A clock set backwards can therefore never make expired
data readable again or stamp an event earlier than its predecessor. A clock set far forwards errs
toward forgetting early, which is the privacy-safe direction.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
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
from orvane.kernel.errors import (
    AuthenticationFailedError,
    LedgerClosedError,
    LedgerCorruptError,
    LedgerStorageError,
    UnknownEventError,
)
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
    is_event_id,
)
from orvane.kernel.hashchain import ChainVerifier, VerificationReport
from orvane.kernel.keychain import MasterKeySource
from orvane.kernel.keys import SubjectKeyStore, ensure_master_key_matches, has_master_key_check
from orvane.kernel.schema import open_database
from orvane.kernel.shred import RedactionReceipt
from orvane.kernel.transaction import MAX_META_BYTES, MAX_PAYLOAD_BYTES, WriteTransaction

_log = get_logger(__name__)


class Ledger:
    """Append-only event log with per-subject encryption and crypto-shredding.

    Use as a context manager, or call `close()` when done.
    """

    DEFAULT_PAGE_SIZE: ClassVar[int] = 256
    MAX_PAYLOAD_BYTES: ClassVar[int] = MAX_PAYLOAD_BYTES
    MAX_META_BYTES: ClassVar[int] = MAX_META_BYTES

    def __init__(
        self,
        path: Path,
        *,
        master_keys: MasterKeySource,
        clock: Clock,
        retention: RetentionPolicy | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> None:
        """Open or create the Ledger at `path`, check its master key and enforce retention.

        Args:
            path: The database file. Its directory is made private to the user.
            master_keys: Where the master key comes from (the OS keychain in production). A new
                key is created only for a brand-new Ledger.
            clock: Source of time for timestamps, rotation and expiry.
            retention: Lifetimes per data class; defaults to the blueprint's.
            page_size: Records fetched per database round trip when scanning.

        Raises:
            ValueError: If `page_size` is not positive.
            LedgerError: If the database cannot be opened safely, belongs to another master key,
                is damaged, or uses a newer schema.
            MasterKeyMissingError: If an existing Ledger's master key is not in the keychain.
            KeychainUnavailableError: If the keychain cannot be used.
        """
        if page_size < 1:
            raise ValueError("page_size must be positive")
        self._lock = threading.Lock()
        self._clock = clock
        self._page_size = page_size
        self._db: sqlite3.Connection | None = open_database(path)
        try:
            master = self._load_master_key(self._db, master_keys)
            self._keys = SubjectKeyStore(self._db, master, retention or RetentionPolicy())
            self._high_water_us = store.latest_ts_us(self._db)
            with self._write() as txn:
                ensure_master_key_matches(self._db, master)
                shred.enforce_retention(txn)
            self._checkpoint()
        except BaseException:
            self.close()
            raise
        _log.info("ledger.opened")

    def append(self, event: NewEvent) -> LedgerRecord:
        """Encrypt, chain and durably store `event`.

        Returns:
            The stored record (ciphertext only).

        Raises:
            SecretDataRefusedError: For Secret data.
            ReservedEventTypeError: For kernel-only event types.
            ReservedSubjectError: For the kernel's own subject.
            InvalidEventError: For oversized or non-canonical content.
            LedgerStorageError: If the database fails; nothing is committed.
            LedgerClosedError: After `close()`.
        """
        with self._write() as txn:
            return txn.append(event)

    def get(self, event_id: EventId) -> OpenedEvent:
        """Return one event with its content revealed or marked forgotten.

        Raises:
            UnknownEventError: If no event has this id. The id is never echoed back, because it
                may come from untrusted input.
            LedgerCorruptError: If the event cannot be decoded or authenticated.
        """
        if not is_event_id(event_id):
            raise UnknownEventError("no event has the requested id")
        with self._read() as db:
            return self._open_record(store.fetch_by_id(db, event_id))

    def iter_events(
        self, *, session: SessionId | None = None, after_seq: int = 0
    ) -> Iterator[OpenedEvent]:
        """Yield events in sequence order, optionally for one session or after a position.

        Events are fetched in pages and the lock is released between pages, so writers are never
        blocked for the length of a scan. Events appended during iteration are included.
        """
        while True:
            with self._read() as db:
                page = store.fetch_page(
                    db, after_seq=after_seq, session=session, limit=self._page_size
                )
                opened = [self._open_record(record) for record in page]
            yield from opened
            if len(page) < self._page_size:
                return
            after_seq = page[-1].seq

    def verify(self) -> VerificationReport:
        """Check the whole hash chain. Needs no keys, so it also covers forgotten events.

        Raises:
            LedgerTamperedError: At the first record that breaks the chain.
            LedgerCorruptError: If a record cannot be decoded at all.
        """
        verifier, after_seq = ChainVerifier(), 0
        while True:
            with self._read() as db:
                page = store.fetch_page(
                    db, after_seq=after_seq, session=None, limit=self._page_size
                )
            for record in page:
                verifier.check(record)
            if len(page) < self._page_size:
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

        Raises:
            ReservedSubjectError: For the kernel's own subject.
        """
        with self._write() as txn:
            receipt = shred.forget_subject(txn, subject, session=session, actor=actor)
        return self._finish_redaction(receipt)

    def enforce_retention(self) -> RedactionReceipt:
        """Shred keys whose data-class lifetime has ended. Safe to call at any time."""
        with self._write() as txn:
            receipt = shred.enforce_retention(txn)
        return self._finish_redaction(receipt)

    def close(self) -> None:
        """Close the database. Idempotent."""
        with self._lock:
            self._discard_connection()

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

    @staticmethod
    def _load_master_key(db: sqlite3.Connection, source: MasterKeySource) -> SecretKey:
        try:
            initialized = has_master_key_check(db)
        except sqlite3.Error as err:
            raise LedgerStorageError("the ledger database cannot be read") from err
        return source.load() if initialized else source.load_or_create()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            db = self._require_open()
            try:
                yield db
            except sqlite3.Error as err:
                raise LedgerStorageError("a ledger read failed") from err

    @contextmanager
    def _write(self) -> Iterator[WriteTransaction]:
        with self._lock:
            db = self._require_open()
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.Error as err:
                raise LedgerStorageError("the ledger could not start a write") from err
            try:
                yield WriteTransaction(db, self._keys, self._advance_time())
                db.execute("COMMIT")
            except BaseException as err:
                self._roll_back(db)
                if isinstance(err, sqlite3.Error):
                    raise LedgerStorageError("a ledger write failed and was rolled back") from err
                raise

    def _roll_back(self, db: sqlite3.Connection) -> None:
        """Undo the open transaction; if even that fails, close rather than continue half-done.

        SQLite may already have rolled back on its own (disk full, I/O error), so ROLLBACK is
        issued only while a transaction is still open. Closing the connection discards any
        uncommitted work, so the Ledger can never serve or extend a half-written transaction.
        """
        if not db.in_transaction:
            return
        try:
            db.execute("ROLLBACK")
        except sqlite3.Error:
            _log.error("ledger.rollback_failed")
            self._discard_connection()

    def _discard_connection(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    def _require_open(self) -> sqlite3.Connection:
        if self._db is None:
            raise LedgerClosedError("the ledger is closed")
        return self._db

    def _advance_time(self) -> int:
        """Return the effective time in microseconds. Call only while holding the lock."""
        self._high_water_us = max(self._high_water_us, to_epoch_us(self._clock.now()))
        return self._high_water_us

    def _open_record(self, record: LedgerRecord) -> OpenedEvent:
        event = record.event
        key = self._keys.lookup(event.key_id, self._advance_time())
        if isinstance(key, ForgetReason):
            return OpenedEvent(record=record, content=Forgotten(key))
        payload = _decrypt(key, record, event.payload_ct, Purpose.EVENT_PAYLOAD)
        undo = (
            None
            if event.undo_ct is None
            else _decrypt(key, record, event.undo_ct, Purpose.EVENT_UNDO)
        )
        return OpenedEvent(record=record, content=Revealed(payload=payload, undo=undo))

    def _finish_redaction(self, receipt: RedactionReceipt) -> RedactionReceipt:
        if not receipt.key_ids:
            return receipt
        finished = replace(receipt, residue_cleared=self._checkpoint())
        _log.info(
            "ledger.redaction",
            keys_shredded=len(finished.key_ids),
            residue_cleared=finished.residue_cleared,
        )
        return finished

    def _checkpoint(self) -> bool:
        """Move the write-ahead log into the database and truncate it.

        Returns:
            Whether the log was fully truncated. Another process reading the database can prevent
            that; the residue is then cleared by a later checkpoint.
        """
        with self._read() as db:
            busy, _, _ = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if busy:
            _log.warning("ledger.checkpoint_busy")
        return not busy


def _decrypt(key: SecretKey, record: LedgerRecord, sealed: bytes, purpose: Purpose) -> JsonValue:
    ad = associated_data(purpose, record.event.id, record.event.key_id)
    try:
        return decode_json(unseal(key, sealed, ad))
    except (AuthenticationFailedError, ValueError) as err:
        raise LedgerCorruptError(f"event at seq {record.seq} cannot be decrypted") from err
