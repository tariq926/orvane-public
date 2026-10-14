"""The Ledger master key and where it lives.

The master key never touches the database. It sits in the OS keychain (Secret Service on Linux)
and only wraps subject keys. Destroying it makes every payload unreadable at once (ADR 0002).
"""

from __future__ import annotations

from typing import Final, Protocol

from keyring.errors import KeyringError

from orvane.kernel.crypto import SecretKey
from orvane.kernel.errors import KeychainUnavailableError, MasterKeyCorruptError

SERVICE_NAME: Final = "orvane"
MASTER_KEY_ENTRY: Final = "ledger-master-key.v1"


class MasterKeySource(Protocol):
    """Provides the Ledger master key."""

    def load_or_create(self) -> SecretKey:
        """Return the master key, creating and storing it on first use."""
        ...


class PasswordStore(Protocol):
    """The subset of the `keyring` API this module uses. The `keyring` module satisfies it."""

    def get_password(self, service_name: str, username: str, /) -> str | None:
        """Return the stored secret, or `None` if there is no entry."""
        ...

    def set_password(self, service_name: str, username: str, password: str, /) -> None:
        """Store a secret, replacing any existing entry."""
        ...


class KeyringMasterKeySource:
    """Keeps the master key in an OS keychain."""

    def __init__(
        self,
        store: PasswordStore,
        *,
        service: str = SERVICE_NAME,
        entry: str = MASTER_KEY_ENTRY,
    ) -> None:
        """Bind to a keychain entry.

        Args:
            store: The keychain; pass the `keyring` module in production.
            service: Keychain service name.
            entry: Keychain entry (username) holding the key.
        """
        self._store = store
        self._service = service
        self._entry = entry

    def load_or_create(self) -> SecretKey:
        """Return the stored master key, creating one if the entry does not exist.

        A malformed entry is reported, never replaced: overwriting it would silently orphan every
        payload encrypted under the old key.

        Raises:
            KeychainUnavailableError: If the keychain fails or does not persist the new key.
            MasterKeyCorruptError: If the entry exists but does not hold a valid key.
        """
        try:
            stored = self._store.get_password(self._service, self._entry)
            if stored is None:
                return self._create()
        except KeyringError as err:
            raise KeychainUnavailableError("the OS keychain is unavailable") from err
        try:
            return SecretKey.from_text(stored)
        except ValueError as err:
            raise MasterKeyCorruptError("the keychain entry is not a valid master key") from err

    def _create(self) -> SecretKey:
        key = SecretKey.generate()
        self._store.set_password(self._service, self._entry, key.to_text())
        if self._store.get_password(self._service, self._entry) != key.to_text():
            raise KeychainUnavailableError("the OS keychain did not persist the master key")
        return key
