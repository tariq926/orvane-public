"""Per-client API tokens stored in the OS keychain (U21)."""

from __future__ import annotations

import secrets
from typing import Final, Protocol

from orvane.kernel.keychain import SERVICE_NAME

CLIENT_TOKEN_ENTRY: Final = "daemon-client-token.v1"


class PasswordStore(Protocol):
    """Subset of the keyring API."""

    def get_password(self, service_name: str, username: str, /) -> str | None:
        """Return the stored secret, or `None` if there is no entry."""

    def set_password(self, service_name: str, username: str, password: str, /) -> None:
        """Store a secret, replacing any existing entry."""


def load_or_create_client_token(store: PasswordStore) -> str:
    """Return the daemon client token, creating one on first use."""
    existing = store.get_password(SERVICE_NAME, CLIENT_TOKEN_ENTRY)
    if existing:
        return existing
    token = secrets.token_urlsafe(32)
    store.set_password(SERVICE_NAME, CLIENT_TOKEN_ENTRY, token)
    return token


def authorize(headers: dict[str, str], expected: str) -> bool:
    """Return whether `headers` carry the expected bearer token."""
    auth = headers.get("authorization", "")
    prefix = "Bearer "
    if not auth.startswith(prefix):
        return False
    return secrets.compare_digest(auth[len(prefix) :], expected)
