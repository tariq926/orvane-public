"""Errors raised by the kernel: the Ledger, replay and projections.

Messages identify *where* a problem is (sequence numbers, event ids) and never *what* an event
contains, because payloads are private and may hold untrusted text (AGENTS.md invariant 6).
"""

from __future__ import annotations

from enum import StrEnum

from orvane.common.errors import OrvaneError


class LedgerError(OrvaneError):
    """Base class for every Ledger failure."""


class InvalidEventError(LedgerError):
    """An event was rejected before anything was written."""


class SecretDataRefusedError(InvalidEventError):
    """Secret-class data was offered to the Ledger; it belongs only in the OS keychain."""


class ReservedEventTypeError(InvalidEventError):
    """A caller tried to append an event type that only the kernel may emit."""


class UnknownEventTypeError(InvalidEventError):
    """The event type is not in the registry, so the Ledger does not know its shape."""


class ActorNotAllowedError(InvalidEventError):
    """The event type may not be written by this actor, such as model output from a skill."""


class DataClassNotAllowedError(InvalidEventError):
    """The event type is not declared to carry data of this class."""


class EventPart(StrEnum):
    """The parts of an event that have a schema."""

    PAYLOAD = "payload"
    META = "meta"
    UNDO = "undo"


class EventSchemaError(InvalidEventError):
    """Part of an event does not match the schema registered for its type."""

    def __init__(self, event_type: str, part: EventPart, codes: tuple[str, ...]) -> None:
        """Record what failed to validate.

        Args:
            event_type: The registered type the event claimed.
            part: Which part failed.
            codes: Pydantic error codes such as `missing`, never the offending values.
        """
        super().__init__(f"{event_type} {part.value} does not match its schema: {', '.join(codes)}")
        self.event_type = event_type
        self.part = part
        self.codes = codes


class UnknownEventError(LedgerError):
    """No event with the requested id exists."""


class ReservedSubjectError(LedgerError):
    """A caller tried to write to or forget a subject that belongs to the kernel."""


class LedgerClosedError(LedgerError):
    """The Ledger was used after `close()`, or closed itself after an unrecoverable failure."""


class LedgerStorageError(LedgerError):
    """The database failed (disk full, I/O error, lock timeout). Nothing was committed."""


class LedgerCorruptError(LedgerError):
    """Stored data cannot be decoded or authenticated.

    Distinct from forgetting: a shredded or expired payload is a normal state, while corruption
    means the database was damaged or modified outside the Ledger.
    """


class UnsupportedSchemaError(LedgerError):
    """The database was written by a newer Orvane than this one."""


class AuthenticationFailedError(LedgerError):
    """A ciphertext failed authentication: wrong key, wrong context or modified bytes."""


class KeychainUnavailableError(LedgerError):
    """The OS keychain could not provide or durably store the master key."""


class MasterKeyMissingError(LedgerError):
    """An existing Ledger's master key is not in the keychain; a new one is never substituted."""


class MasterKeyCorruptError(LedgerError):
    """The keychain holds an entry for the master key, but it is not a valid key."""


class MasterKeyMismatchError(LedgerError):
    """The master key is valid but is not the one this Ledger was created with."""


class ReplayError(OrvaneError):
    """Base class for replay failures. Not a `LedgerError`: the Ledger itself is fine."""


class ReplayUnavailableError(ReplayError):
    """A session cannot be replayed: its model calls were forgotten or are malformed."""


class ReplayDivergenceError(ReplayError):
    """A replayed run asked the model something other than what was recorded."""

    def __init__(self, index: int, reason: str) -> None:
        """Record where the run diverged.

        Args:
            index: Zero-based position of the model call that diverged.
            reason: Which kind of divergence, never the request content.
        """
        super().__init__(f"replay diverged at model call {index}: {reason}")
        self.index = index


class ProjectionError(OrvaneError):
    """Base class for projection failures. Every view has been cleared when one is raised."""


class ProjectionsHaltedError(ProjectionError):
    """Nothing is applying events any more, so a wait for a position can never finish."""


class ProjectionFailedError(ProjectionError):
    """A projection raised while applying an event; every projection was cleared."""

    def __init__(self, seq: int, projection: str) -> None:
        """Record where applying failed.

        Args:
            seq: Sequence number of the event being applied.
            projection: Class name of the projection that raised, never event content.
        """
        super().__init__(f"projection {projection} failed at seq {seq}")
        self.seq = seq
        self.projection = projection


class ChainBreak(StrEnum):
    """The ways a hash chain can fail verification."""

    SEQUENCE_GAP = "sequence_gap"
    PREV_HASH_MISMATCH = "prev_hash_mismatch"
    HASH_MISMATCH = "hash_mismatch"


class LedgerTamperedError(LedgerError):
    """The hash chain is broken: an event was edited, removed, inserted or reordered."""

    def __init__(self, seq: int, reason: ChainBreak) -> None:
        """Record where and how the chain broke.

        Args:
            seq: Sequence number of the first record that failed verification.
            reason: Which check failed.
        """
        super().__init__(f"ledger chain broken at seq {seq}: {reason.value}")
        self.seq = seq
        self.reason = reason
