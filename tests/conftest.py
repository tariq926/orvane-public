"""Fixtures shared by every test suite."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fakes import FakeClock, StaticMasterKeySource, freeform_registry

from orvane.action.ledger import ACTION_EVENT_SPECS
from orvane.cloud_router.meter import CLOUD_EVENT_SPECS
from orvane.glassbox.approvals import APPROVAL_EVENT_SPECS
from orvane.glassbox.egress_events import EGRESS_EVENT_SPECS
from orvane.glassbox.explain import REQUEST_EVENT_SPECS
from orvane.glassbox.safety import SAFETY_EVENT_SPECS
from orvane.kernel.data_classes import RetentionPolicy
from orvane.kernel.ledger import Ledger
from orvane.kernel.registry import EventRegistry


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def master_keys() -> StaticMasterKeySource:
    return StaticMasterKeySource()


@pytest.fixture
def ledger_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "ledger.db"


@pytest.fixture
def open_ledger(
    ledger_path: Path, clock: FakeClock, master_keys: StaticMasterKeySource
) -> Iterator[Callable[..., Ledger]]:
    """Open ledgers on the shared path and close every one of them after the test."""
    opened: list[Ledger] = []

    def _open(
        retention: RetentionPolicy | None = None,
        page_size: int = Ledger.DEFAULT_PAGE_SIZE,
        registry: EventRegistry | None = None,
    ) -> Ledger:
        ledger = Ledger(
            ledger_path,
            master_keys=master_keys,
            clock=clock,
            registry=registry if registry is not None else freeform_registry(),
            retention=retention,
            page_size=page_size,
        )
        opened.append(ledger)
        return ledger

    yield _open
    for ledger in opened:
        ledger.close()


@pytest.fixture
def ledger(open_ledger: Callable[..., Ledger]) -> Ledger:
    return open_ledger()


@pytest.fixture
def action_ledger(open_ledger: Callable[..., Ledger]) -> Ledger:
    """A Ledger that accepts the action plane's and the kill switch's events."""
    specs = (
        *ACTION_EVENT_SPECS,
        *SAFETY_EVENT_SPECS,
        *APPROVAL_EVENT_SPECS,
        *REQUEST_EVENT_SPECS,
        *EGRESS_EVENT_SPECS,
        *CLOUD_EVENT_SPECS,
    )
    return open_ledger(registry=EventRegistry(specs))
