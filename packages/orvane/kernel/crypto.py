"""Authenticated encryption for Ledger payloads and subject keys (ADR 0002).

ChaCha20-Poly1305 with a random 96-bit nonce prepended to each ciphertext. Associated data binds
every ciphertext to its purpose and owners, so ciphertext copied elsewhere fails to open.
"""

from __future__ import annotations

import base64
import binascii
import secrets
from contextlib import suppress
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final, Self

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from orvane.kernel.errors import AuthenticationFailedError

KEY_BYTES: Final = 32
NONCE_BYTES: Final = 12
_AD_VERSION: Final = b"orvane.aead.v1"


class Purpose(StrEnum):
    """What a ciphertext protects. Part of the associated data."""

    EVENT_PAYLOAD = "event.payload"
    EVENT_UNDO = "event.undo"
    SUBJECT_KEY = "subject.key"
    MASTER_KEY_CHECK = "master.check"


@dataclass(frozen=True, slots=True)
class SecretKey:
    """A 256-bit symmetric key whose bytes never appear in `repr` or `str`."""

    material: bytes = field(repr=False)

    def __post_init__(self) -> None:
        """Reject keys of the wrong length.

        Raises:
            ValueError: If the key is not exactly 32 bytes.
        """
        if len(self.material) != KEY_BYTES:
            raise ValueError(f"secret key must be {KEY_BYTES} bytes")

    def __repr__(self) -> str:
        """Return a representation that never contains key material."""
        return "SecretKey(<redacted>)"

    __str__ = __repr__

    @classmethod
    def generate(cls) -> Self:
        """Return a new key from the operating system's CSPRNG."""
        return cls(secrets.token_bytes(KEY_BYTES))

    @classmethod
    def from_text(cls, text: str) -> Self:
        """Decode a key produced by `to_text`.

        Raises:
            ValueError: If the text is not base64 of exactly 32 bytes.
        """
        # Raised after the `suppress` block so that it does not chain the original: a
        # `UnicodeEncodeError` holds the whole key text.
        with suppress(binascii.Error, UnicodeEncodeError):
            return cls(base64.b64decode(text.encode("ascii"), validate=True))
        raise ValueError("secret key text is not valid base64")

    def to_text(self) -> str:
        """Encode the key as base64 for storage in a text-only keychain."""
        return base64.b64encode(self.material).decode("ascii")


def associated_data(purpose: Purpose, *parts: str) -> bytes:
    """Build unambiguous associated data from a purpose and identifying parts.

    Each part is length-prefixed, so `("ab", "c")` and `("a", "bc")` never collide.
    """
    encoded = bytearray(_AD_VERSION)
    for part in (purpose.value, *parts):
        data = part.encode("utf-8")
        encoded += len(data).to_bytes(4, "big") + data
    return bytes(encoded)


def seal(key: SecretKey, plaintext: bytes, ad: bytes) -> bytes:
    """Encrypt and authenticate `plaintext`, bound to `ad`.

    Returns:
        The nonce followed by the ciphertext and tag.
    """
    nonce = secrets.token_bytes(NONCE_BYTES)
    return nonce + ChaCha20Poly1305(key.material).encrypt(nonce, plaintext, ad)


def unseal(key: SecretKey, sealed: bytes, ad: bytes) -> bytes:
    """Authenticate and decrypt the output of `seal`.

    Raises:
        AuthenticationFailedError: If the key or associated data is wrong, or the bytes were
            modified or truncated.
    """
    nonce, ciphertext = sealed[:NONCE_BYTES], sealed[NONCE_BYTES:]
    if len(nonce) != NONCE_BYTES:
        raise AuthenticationFailedError("ciphertext is too short")
    try:
        return ChaCha20Poly1305(key.material).decrypt(nonce, ciphertext, ad)
    except InvalidTag as err:
        raise AuthenticationFailedError("ciphertext failed authentication") from err
