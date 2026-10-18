"""Ledger paths and session ids for the daemon process."""

from __future__ import annotations

import os
import secrets
from pathlib import Path
from typing import Final

from orvane.action.ledger import ACTION_EVENT_SPECS
from orvane.cloud_router.meter import CLOUD_EVENT_SPECS
from orvane.common.clock import SystemClock
from orvane.glassbox.approvals import APPROVAL_EVENT_SPECS
from orvane.glassbox.egress_events import EGRESS_EVENT_SPECS
from orvane.glassbox.explain import REQUEST_EVENT_SPECS
from orvane.glassbox.safety import SAFETY_EVENT_SPECS
from orvane.kernel.events import SessionId
from orvane.kernel.keychain import MasterKeySource
from orvane.kernel.ledger import Ledger
from orvane.kernel.registry import EventRegistry
from orvane.voice.ledger import VOICE_EVENT_SPECS

DEFAULT_DATA_DIR: Final = Path("~/.local/share/orvane")


def default_data_dir() -> Path:
    """Return the daemon data directory, creating it if needed."""
    path = Path(os.environ.get("ORVANE_DATA", str(DEFAULT_DATA_DIR.expanduser()))).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def home_trash_dir(home: Path) -> Path:
    """Return the freedesktop home Trash: `$XDG_DATA_HOME/Trash`, by default under `home`."""
    data_home = os.environ.get("XDG_DATA_HOME")
    base = Path(data_home) if data_home and Path(data_home).is_absolute() else home / ".local/share"
    return base / "Trash"


def new_session_id() -> SessionId:
    """Create a new session identifier."""
    return SessionId(f"ses_{secrets.token_hex(8)}")


def open_ledger(*, data_dir: Path, master_keys: MasterKeySource) -> Ledger:
    """Open the Ledger with action and voice event types registered.

    Args:
        data_dir: Holds `ledger.db`.
        master_keys: The OS keychain in the daemon; an in-memory key in tests, so they never
            write to the real keychain.
    """
    registry = EventRegistry(
        (
            *ACTION_EVENT_SPECS,
            *SAFETY_EVENT_SPECS,
            *APPROVAL_EVENT_SPECS,
            *EGRESS_EVENT_SPECS,
            *CLOUD_EVENT_SPECS,
            *REQUEST_EVENT_SPECS,
            *VOICE_EVENT_SPECS,
        )
    )
    return Ledger(
        data_dir / "ledger.db",
        master_keys=master_keys,
        clock=SystemClock(),
        registry=registry,
    )
