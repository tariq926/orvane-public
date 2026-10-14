"""Deterministic fakes for Orvane's injected dependencies.

Fakes implement the same protocols as production code, so tests exercise real behavior without a
real clock, keychain, network or model.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Annotated

from pydantic import ConfigDict, JsonValue, RootModel, StringConstraints

from orvane.kernel.crypto import SecretKey
from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import MasterKeyMissingError
from orvane.kernel.events import (
    EventId,
    KeyId,
    LedgerRecord,
    NewEvent,
    SealedEvent,
    SessionId,
)
from orvane.kernel.registry import EventRegistry, EventSpec

EPOCH_2026 = datetime(2026, 10, 14, 9, 0, tzinfo=UTC)


class AnyJson(RootModel[JsonValue]):
    """Accepts any JSON value: for tests about storage, not about event shapes."""

    model_config = ConfigDict(frozen=True)


MetaKey = Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,32}$")]
MetaToken = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:-]*$")]


class TokenMeta(RootModel[dict[MetaKey, int | float | bool | MetaToken | None]]):
    """Accepts any flat metadata of numbers, flags and tokens: structural, as meta must be."""

    model_config = ConfigDict(frozen=True)


FREEFORM_EVENT_TYPES = ("chat.message", "action.executed", "voice.turn.end")
"""Event types that accept any payload, metadata and undo in tests."""


def freeform_registry() -> EventRegistry:
    """The kernel's event types plus `FREEFORM_EVENT_TYPES`, with schemas that accept anything."""
    storable = frozenset({DataClass.PUBLIC, DataClass.PERSONAL, DataClass.SENSITIVE})
    return EventRegistry(
        EventSpec(
            event_type=name, payload=AnyJson, meta=TokenMeta, undo=AnyJson, data_classes=storable
        )
        for name in FREEFORM_EVENT_TYPES
    )


@dataclass
class FakeClock:
    """A clock that only moves when a test moves it."""

    current: datetime = EPOCH_2026

    def now(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current += delta


@dataclass
class FakeMonotonicClock:
    """A monotonic clock that advances by `step_ns` on every reading, so durations are exact."""

    step_ns: int = 1_000_000
    reading: int = 0

    def monotonic_ns(self) -> int:
        self.reading += self.step_ns
        return self.reading


@dataclass
class StaticMasterKeySource:
    """Holds at most one master key in memory and counts how often it was asked."""

    key: SecretKey | None = field(default_factory=SecretKey.generate)
    loads: int = 0

    def load(self) -> SecretKey:
        self.loads += 1
        if self.key is None:
            raise MasterKeyMissingError("no master key")
        return self.key

    def load_or_create(self) -> SecretKey:
        if self.key is None:
            self.key = SecretKey.generate()
        return self.load()


class FailingConnection:
    """Wraps a real SQLite connection and fails chosen statements, like a full or broken disk."""

    def __init__(
        self, real: sqlite3.Connection, fail_on: set[str], *, sqlite_rolls_back: bool = False
    ) -> None:
        """Fail every statement in `fail_on`.

        With `sqlite_rolls_back`, the failure also aborts the open transaction first, as SQLite
        itself does on disk-full and I/O errors.
        """
        self.real = real
        self.fail_on = fail_on
        self.sqlite_rolls_back = sqlite_rolls_back

    @property
    def in_transaction(self) -> bool:
        return self.real.in_transaction

    def execute(self, sql: str, *args: object) -> sqlite3.Cursor:
        if sql in self.fail_on:
            if self.sqlite_rolls_back and self.real.in_transaction:
                self.real.execute("ROLLBACK")
            raise sqlite3.OperationalError("disk I/O error")
        return self.real.execute(sql, *args)

    def close(self) -> None:
        self.real.close()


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


@dataclass
class FakeRuntimeGuard:
    """Counts runtime owner checks, trusting the runtime unless given a `refusal` to raise."""

    refusal: Exception | None = None
    checks: int = 0

    async def verify(self) -> None:
        self.checks += 1
        if self.refusal is not None:
            raise self.refusal


class RecordingSink:
    """Remembers every event offered to it and answers with one fixed record."""

    def __init__(self) -> None:
        self.events: list[NewEvent] = []
        self.record = LedgerRecord(
            seq=1,
            event=SealedEvent(
                id=EventId("evt_" + "1" * 32),
                ts_us=0,
                session=SessionId("ses_1"),
                actor="user",
                type="chat.message",
                data_class=DataClass.PERSONAL,
                key_id=KeyId("key_" + "1" * 32),
                payload_ct=b"",
                undo_ct=None,
                meta={},
                caused_by=None,
                taint=(),
            ),
            prev_hash="0" * 64,
            hash="1" * 64,
        )

    async def append(self, event: NewEvent) -> LedgerRecord:
        self.events.append(event)
        return self.record
