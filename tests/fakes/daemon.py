"""Daemon services over a real Ledger and a scripted model, for integration tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fakes import StaticMasterKeySource
from fakes.actions import FakeScreen
from fakes.scripted_backend import STOP, ScriptedBackend, scripted_model_client
from orvane.cognition.backend import StreamChunk
from orvane.kernel.bus import EventBus
from orvane_daemon.composition import DaemonServices, ServiceDeps, build_services
from orvane_daemon.stack import new_session_id, open_ledger

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


@dataclass
class DaemonUnderTest:
    """The daemon's services and the home directory its tools act in."""

    services: DaemonServices
    home: Path
    screen: FakeScreen
    """The daemon terminal's stand-in: the tier 3 codes it would have shown."""

    def close(self) -> None:
        """Close the bus, then the Ledger."""
        self.services.bus.close()
        self.services.ledger.close()


OpenDaemon = Callable[..., DaemonUnderTest]


class FakeKeychain:
    """A keychain holding every Orvane entry, with values no test should ever see reported."""

    def __init__(self, missing: frozenset[str] = frozenset()) -> None:
        self.missing = missing

    def get_password(self, service_name: str, username: str, /) -> str | None:
        return None if username in self.missing else f"secret-value-of-{username}"

    def set_password(self, service_name: str, username: str, password: str, /) -> None:
        raise AssertionError("the self-audit must never write to the keychain")


"""Opens daemon services whose model streams the given chunks (the `open_daemon` fixture)."""


def open_daemon_services(root: Path, *model: StreamChunk) -> DaemonUnderTest:
    """Build daemon services under `root` whose reasoner answers with `model`, then stops.

    Args:
        root: An empty directory for the home, data and applications directories.
        model: Chunks every model call streams before `STOP`.
    """
    home = root / "home"
    home.mkdir()
    data_dir = root / "data"
    data_dir.mkdir()
    applications = root / "applications"
    applications.mkdir()
    ledger = open_ledger(data_dir=data_dir, master_keys=StaticMasterKeySource())
    screen = FakeScreen()
    deps = ServiceDeps(
        config_dir=CONFIG_DIR,
        home=home,
        applications=applications,
        bus=EventBus(ledger),
        ledger=ledger,
        session=new_session_id(),
        data_dir=data_dir,
        trash=home / ".local/share/Trash",
        model_client=scripted_model_client(ScriptedBackend(*model, STOP)),
        code_display=screen,
        keychain=FakeKeychain(),
    )
    services, _http = build_services(deps)
    return DaemonUnderTest(services, home, screen)
