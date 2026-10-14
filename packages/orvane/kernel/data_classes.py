"""Data classes and how long each may be kept (blueprint U14).

Every event carries one data class. The class decides whether the Ledger may store it at all and
when its encryption key is destroyed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from orvane.kernel.errors import SecretDataRefusedError


class DataClass(StrEnum):
    """Sensitivity of a piece of data, from least to most protected."""

    PUBLIC = "public"
    PERSONAL = "personal"
    SENSITIVE = "sensitive"
    # A class label, not a credential; bandit and ruff misread the literal as a password.
    SECRET = "secret"  # noqa: S105  # nosec B105


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """How long encrypted payloads stay readable, per data class.

    Subject keys accept new writes for `rotation`, then keep decrypting until the data-class
    lifetime, counted from key creation, has passed. An event therefore stays readable for between
    `lifetime - rotation` and `lifetime`, and never longer. Short rotation also keeps the number of
    messages per key far below the random-nonce safety limit (ADR 0002).

    Attributes:
        public: Lifetime of Public data; `None` keeps it indefinitely.
        personal: Lifetime of Personal data.
        sensitive: Lifetime of Sensitive data.
        rotation: How long one subject key accepts new events.
    """

    public: timedelta | None = None
    personal: timedelta = timedelta(days=90)
    sensitive: timedelta = timedelta(days=7)
    rotation: timedelta = timedelta(days=1)

    def __post_init__(self) -> None:
        """Reject durations that would make retention meaningless.

        Raises:
            ValueError: If any duration is not positive, or rotation outlasts a lifetime.
        """
        finite = [d for d in (self.public, self.personal, self.sensitive) if d is not None]
        if any(duration <= timedelta(0) for duration in [*finite, self.rotation]):
            raise ValueError("retention durations must be positive")
        if any(self.rotation > lifetime for lifetime in finite):
            raise ValueError("key rotation must not be longer than any data-class lifetime")

    def lifetime(self, data_class: DataClass) -> timedelta | None:
        """Return how long data of `data_class` stays readable.

        Args:
            data_class: The class of the data being stored.

        Returns:
            The lifetime, or `None` if the data is kept indefinitely.

        Raises:
            SecretDataRefusedError: For Secret data, which is never stored.
        """
        match data_class:
            case DataClass.PUBLIC:
                return self.public
            case DataClass.PERSONAL:
                return self.personal
            case DataClass.SENSITIVE:
                return self.sensitive
            case DataClass.SECRET:
                raise SecretDataRefusedError("secret data is never stored in the ledger")
