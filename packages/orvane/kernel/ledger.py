"""The Ledger: Orvane's append-only, encrypted, hash-chained event log (blueprint U1).

This module is the facade the rest of Orvane uses. It owns the database connection, serializes
access with a lock, and wraps every write in one SQLite transaction. The Ledger is synchronous and
thread-safe; async callers run it through `asyncio.to_thread` so the event loop never blocks.

The Ledger trusts the injected clock (ADR 0003). Order comes from sequence numbers, never from
timestamps. Expiry, once a read observes it, is made permanent on the spot by shredding, so setting
the clock back can never make expired data readable again.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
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
from orvane.kernel.encoded import MAX_META_BYTES, MAX_PAYLOAD_BYTES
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
from orvane.kernel.registry import EventRegistry
from orvane.kernel.schema import open_database
from orvane.kernel.shred import RedactionReceipt
from orvane.kernel.transaction import WriteTransaction

_log = get_logger(__name__)

CommitListener = Callable[[int], None]
"""Called with the new head sequence number after a commit that appended events."""


class Ledger:
    """Append-only event log with per-subject encryption and crypto-shredding.

    Use as a context manager, or call `close()` when done.
    """

    DEFAULT_PAGE_SIZE: ClassVar[int] = 256
    MAX_PAYLOAD_BYTES: ClassVar[int] = MAX_PAYLOAD_BYTES
    MAX_META_BYTES: ClassVar[int] = MAX_META_BYTES

    def __init__(  # noqa: PLR0913
        # Every argument after `path` is keyword-only and an independent injected dependency or
        # setting; bundling them into an options object would only hide that.
        self,
        path: Path,
        *,
        master_keys: MasterKeySource,
        clock: Clock,
        registry: EventRegistry,
        retention: RetentionPolicy | None = None,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> None:
        """Open or create the Ledger at `path`, check its master key and enforce retention.

        Args:
            path: The database file. Its directory is made private to the user.
            master_keys: Where the master key comes from (the OS keychain in production). A new
                key is created only for a brand-new Ledger.
            clock: Source of time for timestamps, rotation and expiry.
            registry: The event types this Ledger accepts; every append is validated against it.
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
        # Separate from `_lock`, which is held during database I/O, so registering a listener
        # from an event loop never waits for a scan or a write.
        self._listeners_lock = threading.Lock()
        self._listeners: list[CommitListener] = []
        self._forget_generation = 0
        self._clock = clock
        self._registry = registry
        self._page_size = page_size
        self._db: sqlite3.Connection | None = open_database(path)
        try:
            master = self._load_master_key(self._db, master_keys)
            self._keys = SubjectKeyStore(self._db, master, retention or RetentionPolicy())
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
            InvalidEventError: If the event does not match its registered spec, or its content is
                oversized.
            LedgerStorageError: If the database fails; nothing is committed.
            LedgerClosedError: After `close()`.
        """
        with self._write() as txn:
            return txn.append(event)

    def head_seq(self) -> int:
        """Return the sequence number of the newest event, or 0 for an empty Ledger."""
        with self._read() as db:
            seq, _ = store.head(db)
        return seq

    @property
    def forget_generation(self) -> int:
        """A counter that increases each time a commit shreds keys.

        It is updated before commit listeners run, so anyone holding plaintext read earlier can
        compare it with the value seen at read time and discard what may now be forgotten. Reading
        it takes no lock: it is a single int that only ever grows.
        """
        return self._forget_generation

    def time_until_next_expiry(self) -> timedelta | None:
        """Return how long until the next key that is not yet shredded expires, by this clock.

        Used to schedule `enforce_retention`. Measured with the Ledger's own clock, so a scheduler
        cannot disagree with the Ledger about what time it is. Zero if a key is already due;
        `None` if no key will ever expire.
        """
        with self._read() as db:
            expires_us = SubjectKeyStore.next_expiry_us(db)
        if expires_us is None:
            return None
        return max(timedelta(0), timedelta(microseconds=expires_us - self._now_us()))

    def add_commit_listener(self, listener: CommitListener) -> None:
        """Call `listener(head_seq)` after every commit that appended events.

        Listeners run on the committing thread, after the commit and outside the Ledger's lock,
        so they may read the Ledger. They must be quick and must not raise; one that raises is
        logged and skipped, because the events it would report are already durable. Registering
        never waits for database work.
        """
        with self._listeners_lock:
            self._listeners.append(listener)

    def remove_commit_listener(self, listener: CommitListener) -> None:
        """Stop calling `listener`. Removing an unknown listener is a no-op. Never waits for I/O."""
        with self._listeners_lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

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
            opened = self._open_record(store.fetch_by_id(db, event_id))
        self._make_expiry_permanent([opened])
        return opened

    def iter_events(
        self, *, session: SessionId | None = None, after_seq: int = 0
    ) -> Iterator[OpenedEvent]:
        """Yield events in sequence order, optionally for one session or after a position.

        Events are fetched in pages and the lock is released between pages, so writers are never
        blocked for the length of a scan. Events appended during iteration are included, which
        covers the `redaction` event recorded when the scan itself observes expired keys.
        """
        while True:
            with self._read() as db:
                page = store.fetch_page(
                    db, after_seq=after_seq, session=session, limit=self._page_size
                )
                opened = [self._open_record(record) for record in page]
            shredded = self._make_expiry_permanent(opened)
            yield from opened
            if not page or (len(page) < self._page_size and not shredded):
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
                txn = WriteTransaction(db, self._keys, self._registry, self._now_us())
                yield txn
                db.execute("COMMIT")
            except BaseException as err:
                self._roll_back(db)
                if isinstance(err, sqlite3.Error):
                    raise LedgerStorageError("a ledger write failed and was rolled back") from err
                raise
            if txn.redacted:
                self._forget_generation += 1
            with self._listeners_lock:
                listeners = tuple(self._listeners)
        if txn.last_seq is not None:
            _notify(listeners, txn.last_seq)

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

    def _now_us(self) -> int:
        return to_epoch_us(self._clock.now())

    def _make_expiry_permanent(self, opened: list[OpenedEvent]) -> bool:
        """Shred expired keys as soon as a read notices them.

        Without this, an expired key that the retention job had not reached yet would become
        readable again if the clock were set back.

        Returns:
            Whether keys were shredded (and a `redaction` event appended).
        """
        if not any(o.content == Forgotten(ForgetReason.EXPIRED) for o in opened):
            return False
        return bool(self.enforce_retention().key_ids)

    def _open_record(self, record: LedgerRecord) -> OpenedEvent:
        event = record.event
        key = self._keys.lookup(event.key_id, self._now_us())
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
        try:
            cleared = self._checkpoint()
        except LedgerStorageError:
            # The keys are already destroyed and committed; failing here would tell the caller
            # that nothing was forgotten. Report the uncleared residue instead.
            _log.error("ledger.checkpoint_failed")
            cleared = False
        finished = replace(receipt, residue_cleared=cleared)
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


def _notify(listeners: tuple[CommitListener, ...], head_seq: int) -> None:
    for listener in listeners:
        try:
            listener(head_seq)
        except Exception as err:  # noqa: BLE001
            # The commit is already durable. Raising would report a successful append as failed,
            # so a broken listener is logged (by type only, never message text) and skipped.
            _log.error("ledger.commit_listener_failed", error=type(err).__name__)


def _decrypt(key: SecretKey, record: LedgerRecord, sealed: bytes, purpose: Purpose) -> JsonValue:
    ad = associated_data(purpose, record.event.id, record.event.key_id)
    try:
        return decode_json(unseal(key, sealed, ad))
    except (AuthenticationFailedError, ValueError) as err:
        raise LedgerCorruptError(f"event at seq {record.seq} cannot be decrypted") from err
