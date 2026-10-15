"""Entry point for `orvane-daemon`."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import keyring

from orvane.common.clock import SystemMonotonicClock
from orvane.common.loopback import LoopbackServer
from orvane.kernel.bus import EventBus
from orvane.kernel.keychain import KeyringMasterKeySource, MasterKeySource
from orvane_daemon.api import DaemonApi
from orvane_daemon.auth import load_or_create_client_token
from orvane_daemon.composition import ServiceDeps, build_services
from orvane_daemon.speech import open_speech_engines
from orvane_daemon.stack import default_data_dir, new_session_id, open_ledger
from orvane_daemon.voice import start_voice

DEFAULT_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8741


@dataclass(frozen=True, slots=True)
class DaemonPaths:
    """Where the daemon reads configuration and keeps its data."""

    config_dir: Path
    home: Path
    applications: Path
    data_dir: Path


async def run(paths: DaemonPaths, *, token: str, master_keys: MasterKeySource) -> None:
    """Build services, start voice when its models are installed, and serve the API."""
    ledger = open_ledger(data_dir=paths.data_dir, master_keys=master_keys)
    bus = EventBus(ledger)
    session = new_session_id()
    deps = ServiceDeps(
        config_dir=paths.config_dir,
        home=paths.home,
        applications=paths.applications,
        bus=bus,
        ledger=ledger,
        session=session,
        data_dir=paths.data_dir,
    )
    services, http = build_services(deps)
    api = DaemonApi(services, token)
    host = os.environ.get("ORVANE_DAEMON_HOST", DEFAULT_HOST)
    port = int(os.environ.get("ORVANE_DAEMON_PORT", str(DEFAULT_PORT)))
    server = LoopbackServer(host, port, api)
    try:
        async with open_speech_engines(paths.config_dir, paths.data_dir) as speech:
            voice = await start_voice(
                services, speech, environ=os.environ, clock=SystemMonotonicClock()
            )
            try:
                await server.serve_forever()
            finally:
                if voice is not None:
                    await voice.aclose()
    finally:
        if http is not None:
            await http.aclose()
        bus.close()
        ledger.close()


def main() -> None:
    """CLI entry for `orvane-daemon`."""
    config_dir = Path(os.environ.get("ORVANE_CONFIG", "config")).resolve()
    token = load_or_create_client_token(keyring)
    asyncio.run(
        run(
            DaemonPaths(
                config_dir=config_dir,
                home=Path.home(),
                applications=Path("/usr/share/applications"),
                data_dir=default_data_dir(),
            ),
            token=token,
            master_keys=KeyringMasterKeySource(keyring),
        )
    )


if __name__ == "__main__":
    main()
