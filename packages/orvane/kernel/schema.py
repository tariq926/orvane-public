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
import sys
from pathlib import Path
from typing import Final

from orvane.common.log import get_logger
from orvane.kernel.errors import LedgerError, LedgerStorageError, UnsupportedSchemaError

SCHEMA_VERSION: Final = 1
_MIN_SQLITE: Final = (3, 37, 0)  # STRICT tables
_PRIVATE_FILE: Final = 0o600
_PRIVATE_DIR: Final = 0o700
_SIDE_FILE_SUFFIXES: Final = ("-wal", "-shm", "-journal")
_BUSY_TIMEOUT_SECONDS: Final = 5.0
"""How long to wait for another process (for example a backup) to release the database."""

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
        LedgerError: If SQLite is too old, the path or its directory is unsafe, or WAL mode is
            unavailable.
        LedgerStorageError: If SQLite cannot open or read the file (for example, not a database).
        UnsupportedSchemaError: If the database was written by a newer schema version.
    """
    if sqlite3.sqlite_version_info < _MIN_SQLITE:
        raise LedgerError("the ledger needs SQLite 3.37 or newer")
    _prepare_file(path)
    try:
        connection = sqlite3.connect(
            path, timeout=_BUSY_TIMEOUT_SECONDS, isolation_level=None, check_same_thread=False
        )
    except sqlite3.Error as err:
        raise LedgerStorageError("the ledger database cannot be opened") from err
    try:
        _configure(connection)
        _migrate(connection)
    except sqlite3.Error as err:
        connection.close()
        raise LedgerStorageError("the ledger database cannot be opened") from err
    except BaseException:
        connection.close()
        raise
    return connection


def _prepare_file(path: Path) -> None:
    """Create or check the database file so that only the current user can reach it.

    The directory is the real protection: once it is owned by the user and mode 0700, no other
    user can plant or swap entries in it, which closes the window between these checks and
    SQLite opening the file by name. Every check works on open descriptors, never re-resolving
    the path.
    """
    if sys.platform == "win32":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch(exist_ok=True)
        return
    path.parent.mkdir(mode=_PRIVATE_DIR, parents=True, exist_ok=True)
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as err:
        raise LedgerError("the ledger directory must be a real directory, not a symlink") from err
    try:
        _secure_directory(dir_fd)
        _secure_file(dir_fd, path.name)
        for suffix in _SIDE_FILE_SUFFIXES:
            _check_side_file(dir_fd, path.name + suffix)
    finally:
        os.close(dir_fd)


def _secure_directory(dir_fd: int) -> None:
    info = os.fstat(dir_fd)
    _require_current_user(info)
    _restrict_mode(dir_fd, info, _PRIVATE_DIR)


def _secure_file(dir_fd: int, name: str) -> None:
    try:
        fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, _PRIVATE_FILE, dir_fd=dir_fd)
    except OSError as err:
        raise LedgerError("the ledger file must be a regular file, not a symlink") from err
    try:
        info = os.fstat(fd)
        _require_private_regular_file(info)
        _restrict_mode(fd, info, _PRIVATE_FILE)
    finally:
        os.close(fd)


def _check_side_file(dir_fd: int, name: str) -> None:
    """Refuse SQLite side files that are not the user's own regular files.

    Someone could have planted them before the directory was made private, and SQLite would
    otherwise use them as they are.
    """
    try:
        info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    _require_private_regular_file(info)


def _require_private_regular_file(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise LedgerError("ledger files must be regular files")
    _require_current_user(info)
    if info.st_nlink != 1:
        raise LedgerError("ledger files must not be hard-linked")


def _require_current_user(info: os.stat_result) -> None:
    if info.st_uid != os.getuid():
        raise LedgerError("the ledger must be owned by the current user")


def _restrict_mode(fd: int, info: os.stat_result, mode: int) -> None:
    current = stat.S_IMODE(info.st_mode)
    if current != mode:
        os.fchmod(fd, mode)
        get_logger(__name__).warning(
            "ledger.permissions_tightened", previous_mode=oct(current), mode=oct(mode)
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
