"""Entry point for `orvane-daemon`."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Final

import keyring

from orvane.common.loopback import LoopbackServer
from orvane.kernel.bus import EventBus
from orvane_daemon.api import DaemonApi
from orvane_daemon.auth import load_or_create_client_token
from orvane_daemon.composition import ServiceDeps, build_services
from orvane_daemon.stack import default_data_dir, new_session_id, open_ledger

DEFAULT_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8741


async def run(
    *,
    config_dir: Path,
    home: Path,
    applications: Path,
    token: str,
    data_dir: Path,
) -> None:
    """Build services and serve the loopback API."""
    ledger = open_ledger(data_dir=data_dir)
    bus = EventBus(ledger)
    session = new_session_id()
    deps = ServiceDeps(
        config_dir=config_dir,
        home=home,
        applications=applications,
        bus=bus,
        ledger=ledger,
        session=session,
        data_dir=data_dir,
    )
    services, http = build_services(deps)
    api = DaemonApi(services, token)
    host = os.environ.get("ORVANE_DAEMON_HOST", DEFAULT_HOST)
    port = int(os.environ.get("ORVANE_DAEMON_PORT", str(DEFAULT_PORT)))
    server = LoopbackServer(host, port, api)
    try:
        await server.serve_forever()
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
            config_dir=config_dir,
            home=Path.home(),
            applications=Path("/usr/share/applications"),
            token=token,
            data_dir=default_data_dir(),
        )
    )


if __name__ == "__main__":
    main()
