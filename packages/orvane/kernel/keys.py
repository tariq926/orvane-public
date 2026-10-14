"""Per-subject encryption keys: creation, rotation, lookup and shredding.

Each (subject, data class) pair has one active key at a time. Keys are stored wrapped by the master
key, so the database alone never reveals them. Shredding deletes the wrapped key and leaves a
tombstone, which lets readers tell "forgotten on purpose" apart from "missing because of damage".

All methods run inside a transaction owned by the caller and take the current time explicitly.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import timedelta

from orvane.kernel.crypto import Purpose, SecretKey, associated_data, seal, unseal
from orvane.kernel.data_classes import DataClass, RetentionPolicy
from orvane.kernel.errors import (
    AuthenticationFailedError,
    LedgerCorruptError,
    MasterKeyMismatchError,
)
from orvane.kernel.events import ForgetReason, KeyId, SubjectId, new_key_id


def _to_us(duration: timedelta) -> int:
    return duration // timedelta(microseconds=1)


def has_master_key_check(connection: sqlite3.Connection) -> bool:
    """Return whether this database is already bound to a master key."""
    row = connection.execute("SELECT 1 FROM master_key_check WHERE id = 1").fetchone()
    return row is not None


def ensure_master_key_matches(connection: sqlite3.Connection, master: SecretKey) -> None:
    """Check that `master` is the key this database was created with.

    A brand-new database gets a sealed check value; afterwards the check value must open. Failing
    fast here gives a clear error at startup instead of a corrupt-looking read later.

    Raises:
        MasterKeyMismatchError: If the database belongs to a different master key.
        LedgerCorruptError: If the check value was removed from a database that holds data,
            which would otherwise let any key be accepted.
    """
    ad = associated_data(Purpose.MASTER_KEY_CHECK)
    row = connection.execute("SELECT sealed FROM master_key_check WHERE id = 1").fetchone()
    if row is not None:
        try:
            unseal(master, row[0], ad)
        except AuthenticationFailedError as err:
            raise MasterKeyMismatchError(
                "the keychain master key does not match this ledger"
            ) from err
        return
    holds_data = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM events) OR EXISTS (SELECT 1 FROM subject_keys)"
        " OR EXISTS (SELECT 1 FROM shredded_keys)"
    ).fetchone()[0]
    if holds_data:
        raise LedgerCorruptError("the ledger's master key check is missing")
    connection.execute(
        "INSERT INTO master_key_check (id, sealed) VALUES (1, ?)", (seal(master, b"", ad),)
    )


@dataclass(frozen=True, slots=True)
class ShreddedKey:
    """A key that was just destroyed, and the class of data it protected."""

    key_id: KeyId
    data_class: DataClass


class SubjectKeyStore:
    """Subject keys in the Ledger database, wrapped by the master key."""

    def __init__(
        self, connection: sqlite3.Connection, master: SecretKey, retention: RetentionPolicy
    ) -> None:
        """Bind to an open database.

        Args:
            connection: The Ledger connection; the caller owns transactions.
            master: The key that wraps every subject key.
            retention: Rotation period and per-class lifetimes.
        """
        self._db = connection
        self._master = master
        self._retention = retention

    def key_for_write(
        self, subject: SubjectId, data_class: DataClass, now_us: int
    ) -> tuple[KeyId, SecretKey]:
        """Return the key that new events of this subject and class are encrypted with.

        Reuses the current key while `now_us` is inside its rotation window, otherwise creates
        one. A key created in the future (the clock was wrong and has since been corrected) is
        never reused, so a bad clock cannot stretch a key's lifetime or its message count.

        Raises:
            SecretDataRefusedError: For Secret data.
        """
        lifetime = self._retention.lifetime(data_class)
        row = self._db.execute(
            "SELECT key_id, wrapped FROM subject_keys"
            " WHERE subject = ? AND data_class = ? AND created_us <= ? AND write_until_us > ?"
            " ORDER BY created_us DESC LIMIT 1",
            (subject, data_class.value, now_us, now_us),
        ).fetchone()
        if row is not None:
            key_id = KeyId(row[0])
            return key_id, self._unwrap(key_id, row[1])
        return self._create(subject, data_class, now_us, lifetime)

    def lookup(self, key_id: KeyId, now_us: int) -> SecretKey | ForgetReason:
        """Return the key for reading, or why it can no longer be used.

        Raises:
            LedgerCorruptError: If the key is neither present nor shredded, or fails to unwrap.
        """
        row = self._db.execute(
            "SELECT wrapped, expires_us FROM subject_keys WHERE key_id = ?", (key_id,)
        ).fetchone()
        if row is not None:
            wrapped, expires_us = row
            if expires_us is not None and expires_us <= now_us:
                return ForgetReason.EXPIRED
            return self._unwrap(key_id, wrapped)
        tombstone = self._db.execute(
            "SELECT 1 FROM shredded_keys WHERE key_id = ?", (key_id,)
        ).fetchone()
        if tombstone is None:
            raise LedgerCorruptError(f"key {key_id} is missing but was never shredded")
        return ForgetReason.SHREDDED

    @staticmethod
    def next_expiry_us(connection: sqlite3.Connection) -> int | None:
        """Return the earliest expiry time of any stored key, or `None` if none expires."""
        row = connection.execute(
            "SELECT MIN(expires_us) FROM subject_keys WHERE expires_us IS NOT NULL"
        ).fetchone()
        expires_us: int | None = row[0]
        return expires_us

    def shred_subject(self, subject: SubjectId, now_us: int) -> list[ShreddedKey]:
        """Destroy every key of `subject`, in every data class and rotation."""
        rows = self._db.execute(
            "SELECT key_id, data_class FROM subject_keys WHERE subject = ? ORDER BY created_us",
            (subject,),
        ).fetchall()
        return self._shred(rows, now_us)

    def shred_expired(self, now_us: int) -> list[ShreddedKey]:
        """Destroy every key whose data-class lifetime has ended."""
        rows = self._db.execute(
            "SELECT key_id, data_class FROM subject_keys"
            " WHERE expires_us IS NOT NULL AND expires_us <= ? ORDER BY created_us",
            (now_us,),
        ).fetchall()
        return self._shred(rows, now_us)

    def _shred(self, rows: list[tuple[str, str]], now_us: int) -> list[ShreddedKey]:
        shredded = [ShreddedKey(KeyId(key_id), DataClass(value)) for key_id, value in rows]
        for key in shredded:
            self._db.execute("DELETE FROM subject_keys WHERE key_id = ?", (key.key_id,))
            self._db.execute(
                "INSERT INTO shredded_keys (key_id, shredded_us) VALUES (?, ?)",
                (key.key_id, now_us),
            )
        return shredded

    def _create(
        self, subject: SubjectId, data_class: DataClass, now_us: int, lifetime: timedelta | None
    ) -> tuple[KeyId, SecretKey]:
        key_id, key = new_key_id(), SecretKey.generate()
        expires_us = None if lifetime is None else now_us + _to_us(lifetime)
        self._db.execute(
            "INSERT INTO subject_keys"
            " (key_id, subject, data_class, created_us, write_until_us, expires_us, wrapped)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                key_id,
                subject,
                data_class.value,
                now_us,
                now_us + _to_us(self._retention.rotation),
                expires_us,
                seal(self._master, key.material, self._wrap_ad(key_id)),
            ),
        )
        return key_id, key

    def _unwrap(self, key_id: KeyId, wrapped: bytes) -> SecretKey:
        try:
            return SecretKey(unseal(self._master, wrapped, self._wrap_ad(key_id)))
        except (AuthenticationFailedError, ValueError) as err:
            raise LedgerCorruptError(f"key {key_id} cannot be unwrapped") from err

    @staticmethod
    def _wrap_ad(key_id: KeyId) -> bytes:
        return associated_data(Purpose.SUBJECT_KEY, key_id)
