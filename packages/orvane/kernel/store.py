"""SQL for event rows: the only place that knows how a `LedgerRecord` maps to a table row.

There is deliberately no update or delete function here: events are append-only
(AGENTS.md invariant 4). All statements are fixed literals with bound parameters.
"""

from __future__ import annotations

import sqlite3
from typing import Final

from orvane.kernel.canonical import canonical_json, decode_json
from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import LedgerCorruptError, UnknownEventError
from orvane.kernel.events import EventId, KeyId, LedgerRecord, SealedEvent, SessionId
from orvane.kernel.hashchain import GENESIS_HASH

_SELECT_BY_ID: Final = (
    "SELECT seq, id, ts_us, session, actor, type, data_class, key_id, payload_ct, undo_ct,"
    " meta, caused_by, taint, prev_hash, hash FROM events WHERE id = ?"
)
_SELECT_PAGE: Final = (
    "SELECT seq, id, ts_us, session, actor, type, data_class, key_id, payload_ct, undo_ct,"
    " meta, caused_by, taint, prev_hash, hash FROM events"
    " WHERE seq > ? AND (? IS NULL OR session = ?) ORDER BY seq LIMIT ?"
)

Row = tuple[
    int, str, int, str, str, str, str, str, bytes, bytes | None, str, str | None, str, str, str
]


def head(db: sqlite3.Connection) -> tuple[int, str]:
    """Return the sequence number and hash of the newest record, or `(0, GENESIS_HASH)`."""
    row = db.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    return (0, GENESIS_HASH) if row is None else (row[0], row[1])


def latest_ts_us(db: sqlite3.Connection) -> int:
    """Return the timestamp of the newest record, or 0 for an empty Ledger."""
    row = db.execute("SELECT ts_us FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    return 0 if row is None else int(row[0])


def insert(db: sqlite3.Connection, record: LedgerRecord) -> None:
    """Append `record` as a new row."""
    event = record.event
    db.execute(
        "INSERT INTO events (seq, id, ts_us, session, actor, type, data_class, key_id,"
        " payload_ct, undo_ct, meta, caused_by, taint, prev_hash, hash)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            record.seq,
            event.id,
            event.ts_us,
            event.session,
            event.actor,
            event.type,
            event.data_class.value,
            event.key_id,
            event.payload_ct,
            event.undo_ct,
            canonical_json(dict(event.meta)).decode("utf-8"),
            event.caused_by,
            canonical_json(list(event.taint)).decode("utf-8"),
            record.prev_hash,
            record.hash,
        ),
    )


def fetch_by_id(db: sqlite3.Connection, event_id: EventId) -> LedgerRecord:
    """Return the record with `event_id`.

    Raises:
        UnknownEventError: If there is no such event.
        LedgerCorruptError: If the row cannot be decoded.
    """
    row = db.execute(_SELECT_BY_ID, (event_id,)).fetchone()
    if row is None:
        raise UnknownEventError("no event has the requested id")
    return _decode(row)


def fetch_page(
    db: sqlite3.Connection, *, after_seq: int, session: SessionId | None, limit: int
) -> list[LedgerRecord]:
    """Return up to `limit` records after `after_seq`, in order, optionally for one session."""
    rows = db.execute(_SELECT_PAGE, (after_seq, session, session, limit)).fetchall()
    return [_decode(row) for row in rows]


def _decode(row: Row) -> LedgerRecord:
    (seq, event_id, ts_us, session, actor, event_type, data_class, key_id) = row[:8]
    (payload_ct, undo_ct, meta_text, caused_by, taint_text, prev_hash, digest) = row[8:]
    try:
        meta = decode_json(meta_text.encode("utf-8"))
        taint = decode_json(taint_text.encode("utf-8"))
        klass = DataClass(data_class)
    except ValueError as err:
        raise LedgerCorruptError(f"event at seq {seq} cannot be decoded") from err
    if not isinstance(meta, dict) or not isinstance(taint, list):
        raise LedgerCorruptError(f"event at seq {seq} has malformed metadata")
    sealed = SealedEvent(
        id=EventId(event_id),
        ts_us=ts_us,
        session=SessionId(session),
        actor=actor,
        type=event_type,
        data_class=klass,
        key_id=KeyId(key_id),
        payload_ct=payload_ct,
        undo_ct=undo_ct,
        meta=meta,
        caused_by=None if caused_by is None else EventId(caused_by),
        taint=tuple(str(label) for label in taint),
    )
    return LedgerRecord(seq=seq, event=sealed, prev_hash=prev_hash, hash=digest)
