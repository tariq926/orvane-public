"""The hash chain that makes the Ledger tamper-evident.

Each record's hash covers its sequence number, the previous record's hash, and every field of the
sealed event (ciphertext, not plaintext). Editing, removing, inserting or reordering any record in
the middle of the chain is therefore detectable without decryption keys, and stays detectable after
keys are shredded.

Truncating the newest records cannot be detected from the chain alone; anchoring the head outside
the database is planned for `orvane doctor` (spec u01-ledger, threat question 3).
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from typing import Final

from orvane.kernel.canonical import canonical_json
from orvane.kernel.errors import ChainBreak, LedgerTamperedError
from orvane.kernel.events import LedgerRecord, SealedEvent

GENESIS_HASH: Final = "0" * 64
"""The `prev_hash` of the first record."""

_DOMAIN: Final = b"orvane.ledger.record.v1\x00"


def _b64(data: bytes | None) -> str | None:
    return None if data is None else base64.b64encode(data).decode("ascii")


def compute_hash(seq: int, event: SealedEvent, prev_hash: str) -> str:
    """Return the SHA-256 hex digest that seals `event` at position `seq`.

    The input is a domain-separation prefix followed by canonical JSON of every field, with bytes
    in base64. Timestamps are integers, so no float formatting affects the digest.
    """
    body = {
        "seq": seq,
        "prev_hash": prev_hash,
        "id": event.id,
        "ts_us": event.ts_us,
        "session": event.session,
        "actor": event.actor,
        "type": event.type,
        "data_class": event.data_class.value,
        "key_id": event.key_id,
        "payload_ct": _b64(event.payload_ct),
        "undo_ct": _b64(event.undo_ct),
        "meta": dict(event.meta),
        "caused_by": event.caused_by,
        "taint": list(event.taint),
    }
    return hashlib.sha256(_DOMAIN + canonical_json(body)).hexdigest()


def link(seq: int, event: SealedEvent, prev_hash: str) -> LedgerRecord:
    """Place `event` at `seq` after the record whose hash is `prev_hash`."""
    return LedgerRecord(
        seq=seq, event=event, prev_hash=prev_hash, hash=compute_hash(seq, event, prev_hash)
    )


@dataclass(frozen=True, slots=True)
class VerificationReport:
    """Outcome of a successful chain verification."""

    events_checked: int
    head_hash: str


class ChainVerifier:
    """Checks records one at a time, in order, so any chain verifies in constant memory."""

    def __init__(self) -> None:
        """Start before the first record."""
        self._expected_seq = 1
        self._head_hash = GENESIS_HASH

    def check(self, record: LedgerRecord) -> None:
        """Verify that `record` correctly extends the chain seen so far.

        Raises:
            LedgerTamperedError: With the failing sequence number and which check failed.
        """
        if record.seq != self._expected_seq:
            raise LedgerTamperedError(record.seq, ChainBreak.SEQUENCE_GAP)
        if record.prev_hash != self._head_hash:
            raise LedgerTamperedError(record.seq, ChainBreak.PREV_HASH_MISMATCH)
        if record.hash != compute_hash(record.seq, record.event, record.prev_hash):
            raise LedgerTamperedError(record.seq, ChainBreak.HASH_MISMATCH)
        self._expected_seq += 1
        self._head_hash = record.hash

    def report(self) -> VerificationReport:
        """Summarize the records checked so far."""
        return VerificationReport(events_checked=self._expected_seq - 1, head_hash=self._head_hash)
