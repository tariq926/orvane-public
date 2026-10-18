"""Daemon services over a real Ledger and a scripted model, for integration tests."""

from __future__ import annotations

import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import httpx

from fakes import StaticMasterKeySource
from fakes.actions import FakeScreen
from fakes.scripted_backend import (
    STOP,
    ScriptedBackend,
    SequencedBackend,
    scripted_model_client,
    sequenced_model_client,
)
from orvane.action.ports import NoOpenedApps, OpenedApps
from orvane.cognition.backend import StreamChunk
from orvane.kernel.bus import EventBus
from orvane.online.search import SearchCache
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


def _no_web(request: httpx.Request) -> httpx.Response:
    raise AssertionError("this test did not expect a web request")


def _public(_host: str) -> Sequence[str]:
    """Resolve every test host to a public address, so no test touches real DNS."""
    return ["93.184.215.14"]


def open_daemon_services(  # noqa: PLR0913 - a test builder; every option has a safe default
    root: Path,
    *model: StreamChunk,
    sequenced: SequencedBackend | None = None,
    web: httpx.AsyncBaseTransport | None = None,
    searxng: httpx.AsyncBaseTransport | None = None,
    search_cache: SearchCache | None = None,
    config_overrides: dict[str, str] | None = None,
    cloud: httpx.AsyncBaseTransport | None = None,
    opened_apps: OpenedApps | None = None,
) -> DaemonUnderTest:
    """Build daemon services under `root` whose reasoner answers with `model`, then stops.

    Args:
        root: An empty directory for the home, data and applications directories.
        model: Chunks every model call streams before `STOP`.
        sequenced: Answers each model call in turn instead, for flows with several calls.
        web: The web, for reads; every host resolves to a public address and no request
            reaches the real network.
        searxng: The local search service, for searches; none is reached otherwise.
        search_cache: The search cache, for tests that move its clock.
        config_overrides: Configuration files to replace, by name, in a copy of `config/`.
        cloud: The cloud model's API, for Cloud Router tests; none is reached otherwise.
        opened_apps: The apps Orvane opened, for closing tests; none by default.
    """
    home = root / "home"
    home.mkdir()
    data_dir = root / "data"
    data_dir.mkdir()
    applications = root / "applications"
    applications.mkdir()
    ledger = open_ledger(data_dir=data_dir, master_keys=StaticMasterKeySource())
    # Always use a copy so a developer's git-ignored config/*.local.yaml never leaks into a
    # test; tests control configuration only through `config_overrides`.
    config_dir = root / "daemon-config"
    shutil.copytree(CONFIG_DIR, config_dir, ignore=shutil.ignore_patterns("*.local.yaml"))
    for name, text in (config_overrides or {}).items():
        (config_dir / name).write_text(text, encoding="utf-8")
    screen = FakeScreen()
    deps = ServiceDeps(
        config_dir=config_dir,
        home=home,
        applications=applications,
        app_dirs=(applications,),
        opened_apps=opened_apps or NoOpenedApps(),
        bus=EventBus(ledger),
        ledger=ledger,
        session=new_session_id(),
        data_dir=data_dir,
        trash=home / ".local/share/Trash",
        model_client=(
            sequenced_model_client(sequenced)
            if sequenced is not None
            else scripted_model_client(ScriptedBackend(*model, STOP))
        ),
        code_display=screen,
        keychain=FakeKeychain(),
        web_transport=web or httpx.MockTransport(_no_web),
        web_resolver=_public,
        search_transport=searxng or httpx.MockTransport(_no_web),
        search_cache=search_cache,
        browser=False,
        cloud_transport=cloud or httpx.MockTransport(_no_web),
        cloud_resolver=_public,
    )
    services, _http = build_services(deps)
    return DaemonUnderTest(services, home, screen)
