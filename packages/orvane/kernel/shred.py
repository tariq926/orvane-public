"""Forgetting: the only way data leaves the Ledger (AGENTS.md invariant 4, blueprint U1).

Events are never removed. To forget, the keys that encrypt their payloads are destroyed and a
`redaction` event records *that* something was forgotten: when, by whom, which data classes and
which opaque key ids. It never records *what*: no subject names, no content.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from pydantic import JsonValue

from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import ReservedSubjectError
from orvane.kernel.events import (
    KERNEL_SUBJECT,
    REDACTION_EVENT_TYPE,
    KeyId,
    LedgerRecord,
    NewEvent,
    SessionId,
    SubjectId,
)
from orvane.kernel.keys import ShreddedKey
from orvane.kernel.transaction import WriteTransaction

SYSTEM_SESSION: Final = SessionId("system")
"""Session for work the kernel does on its own, such as retention."""


class RedactionScope(StrEnum):
    """What triggered a redaction."""

    SUBJECT = "subject"
    RETENTION = "retention"


@dataclass(frozen=True, slots=True)
class RedactionReceipt:
    """What a forgetting operation destroyed.

    Attributes:
        key_ids: Keys shredded, oldest first. Empty when there was nothing to forget.
        record: The `redaction` event, or `None` when nothing was shredded and nothing recorded.
        residue_cleared: Whether the write-ahead log was truncated afterwards, so no copy of the
            destroyed keys remains in it. `False` means another process held the database open;
            the next checkpoint (at the latest, the next open) clears it.
    """

    key_ids: tuple[KeyId, ...]
    record: LedgerRecord | None
    residue_cleared: bool


def forget_subject(
    txn: WriteTransaction, subject: SubjectId, *, session: SessionId, actor: str
) -> RedactionReceipt:
    """Shred every key of `subject` and record the redaction.

    Args:
        txn: The open write transaction.
        subject: What to forget.
        session: The session in which forgetting was requested.
        actor: Who requested it.

    Raises:
        ReservedSubjectError: For the kernel's own subject, whose records must stay readable.
    """
    if subject == KERNEL_SUBJECT:
        raise ReservedSubjectError("the kernel subject cannot be forgotten")
    shredded = txn.keys.shred_subject(subject, txn.now_us)
    return _record(txn, shredded, RedactionScope.SUBJECT, session=session, actor=actor)


def enforce_retention(txn: WriteTransaction) -> RedactionReceipt:
    """Shred every key whose data-class lifetime has ended and record the redaction."""
    shredded = txn.keys.shred_expired(txn.now_us)
    return _record(txn, shredded, RedactionScope.RETENTION, session=SYSTEM_SESSION, actor="system")


def _record(
    txn: WriteTransaction,
    shredded: list[ShreddedKey],
    scope: RedactionScope,
    *,
    session: SessionId,
    actor: str,
) -> RedactionReceipt:
    if not shredded:
        return RedactionReceipt(key_ids=(), record=None, residue_cleared=True)
    key_ids = tuple(key.key_id for key in shredded)
    categories: list[JsonValue] = [*sorted({key.data_class.value for key in shredded})]
    recorded_key_ids: list[JsonValue] = [*key_ids]
    redaction = NewEvent(
        session=session,
        actor=actor,
        type=REDACTION_EVENT_TYPE,
        data_class=DataClass.PUBLIC,
        payload={},
        meta={
            "scope": scope.value,
            "categories": categories,
            "keys_shredded": len(shredded),
            "key_ids": recorded_key_ids,
        },
        subject=KERNEL_SUBJECT,
    )
    record = txn.append_reserved(redaction)
    return RedactionReceipt(key_ids=key_ids, record=record, residue_cleared=False)
