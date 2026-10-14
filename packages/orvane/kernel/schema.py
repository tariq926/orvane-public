"""Opening the Ledger database safely and migrating its schema.

The file is private to the user (mode 0600, directory 0700), never a symlink, journaled in WAL
mode with full fsync, and configured to overwrite deleted content so shredded keys do not linger in
free pages. SQLite triggers refuse any UPDATE or DELETE on events as a second line of defense
behind the code itself (AGENTS.md invariant 4).
"""

from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path
from typing import Final

from orvane.common.log import get_logger
from orvane.kernel.errors import LedgerError, UnsupportedSchemaError

SCHEMA_VERSION: Final = 1
_MIN_SQLITE: Final = (3, 37, 0)  # STRICT tables
_PRIVATE_FILE: Final = 0o600
_PRIVATE_DIR: Final = 0o700

_PRAGMAS: Final = (
    "PRAGMA synchronous = FULL",
    "PRAGMA secure_delete = ON",
    "PRAGMA foreign_keys = ON",
    "PRAGMA trusted_schema = OFF",
    "PRAGMA cell_size_check = ON",
)

_SCHEMA_V1: Final = """
BEGIN IMMEDIATE;
CREATE TABLE events (
    seq        INTEGER PRIMARY KEY,
    id         TEXT    NOT NULL UNIQUE,
    ts_us      INTEGER NOT NULL,
    session    TEXT    NOT NULL,
    actor      TEXT    NOT NULL,
    type       TEXT    NOT NULL,
    data_class TEXT    NOT NULL,
    key_id     TEXT    NOT NULL,
    payload_ct BLOB    NOT NULL,
    undo_ct    BLOB,
    meta       TEXT    NOT NULL,
    caused_by  TEXT,
    taint      TEXT    NOT NULL,
    prev_hash  TEXT    NOT NULL,
    hash       TEXT    NOT NULL
) STRICT;
CREATE INDEX events_by_session ON events (session, seq);
CREATE TRIGGER events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'ledger events are append-only'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'ledger events are append-only'); END;
CREATE TABLE subject_keys (
    key_id         TEXT    PRIMARY KEY,
    subject        TEXT    NOT NULL,
    data_class     TEXT    NOT NULL,
    created_us     INTEGER NOT NULL,
    write_until_us INTEGER NOT NULL,
    expires_us     INTEGER,
    wrapped        BLOB    NOT NULL
) STRICT;
CREATE INDEX subject_keys_for_write ON subject_keys (subject, data_class, write_until_us);
CREATE INDEX subject_keys_by_expiry ON subject_keys (expires_us);
CREATE TABLE shredded_keys (
    key_id      TEXT    PRIMARY KEY,
    shredded_us INTEGER NOT NULL
) STRICT;
CREATE TABLE master_key_check (
    id     INTEGER PRIMARY KEY CHECK (id = 1),
    sealed BLOB    NOT NULL
) STRICT;
PRAGMA user_version = 1;
COMMIT;
"""


def open_database(path: Path) -> sqlite3.Connection:
    """Open (creating if needed) the Ledger database at `path` and bring its schema up to date.

    The connection is in autocommit mode; callers manage transactions explicitly. It may be used
    from several threads, provided the caller serializes access.

    Raises:
        LedgerError: If SQLite is too old, the path is a symlink, or WAL mode is unavailable.
        UnsupportedSchemaError: If the database was written by a newer schema version.
    """
    if sqlite3.sqlite_version_info < _MIN_SQLITE:
        raise LedgerError("the ledger needs SQLite 3.37 or newer")
    _prepare_file(path)
    connection = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    try:
        _configure(connection)
        _migrate(connection)
    except BaseException:
        connection.close()
        raise
    return connection


def _prepare_file(path: Path) -> None:
    if path.is_symlink():
        raise LedgerError("the ledger path must not be a symlink")
    path.parent.mkdir(mode=_PRIVATE_DIR, parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        os.close(os.open(path, flags, _PRIVATE_FILE))
    except FileExistsError:
        _tighten_permissions(path)


def _tighten_permissions(path: Path) -> None:
    if os.name != "posix":
        return
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode != _PRIVATE_FILE:
        path.chmod(_PRIVATE_FILE)
        get_logger(__name__).warning(
            "ledger.permissions_tightened", previous_mode=oct(mode), mode=oct(_PRIVATE_FILE)
        )


def _configure(connection: sqlite3.Connection) -> None:
    (mode,) = connection.execute("PRAGMA journal_mode = WAL").fetchone()
    if mode != "wal":
        raise LedgerError("the ledger requires SQLite WAL journaling")
    for pragma in _PRAGMAS:
        connection.execute(pragma)


def _migrate(connection: sqlite3.Connection) -> None:
    (version,) = connection.execute("PRAGMA user_version").fetchone()
    if version > SCHEMA_VERSION:
        raise UnsupportedSchemaError(
            f"ledger schema {version} is newer than supported version {SCHEMA_VERSION}"
        )
    if version == 0:
        connection.executescript(_SCHEMA_V1)
