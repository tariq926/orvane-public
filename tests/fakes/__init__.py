"""Deterministic fakes for Orvane's injected dependencies.

Fakes implement the same protocols as production code, so tests exercise real behavior without a
real clock, keychain, network or model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from orvane.kernel.crypto import SecretKey

EPOCH_2026 = datetime(2026, 10, 14, 9, 0, tzinfo=UTC)


@dataclass
class FakeClock:
    """A clock that only moves when a test moves it."""

    current: datetime = EPOCH_2026

    def now(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current += delta


@dataclass
class StaticMasterKeySource:
    """Returns one fixed master key and counts how often it was asked."""

    key: SecretKey = field(default_factory=SecretKey.generate)
    loads: int = 0

    def load_or_create(self) -> SecretKey:
        self.loads += 1
        return self.key


@dataclass
class InMemoryPasswordStore:
    """A keychain that lives in a dict."""

    entries: dict[tuple[str, str], str] = field(default_factory=dict)

    def get_password(self, service_name: str, username: str, /) -> str | None:
        return self.entries.get((service_name, username))

    def set_password(self, service_name: str, username: str, password: str, /) -> None:
        self.entries[(service_name, username)] = password


@dataclass
class ForgetfulPasswordStore(InMemoryPasswordStore):
    """A keychain that accepts writes but silently drops them, like a misconfigured backend."""

    def set_password(self, service_name: str, username: str, password: str, /) -> None:
        return None


@dataclass
class FailingPasswordStore:
    """A keychain whose backend is unavailable."""

    error: Exception

    def get_password(self, service_name: str, username: str, /) -> str | None:
        raise self.error

    def set_password(self, service_name: str, username: str, password: str, /) -> None:
        raise self.error
