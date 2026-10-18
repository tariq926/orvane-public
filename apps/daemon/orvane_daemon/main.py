"""Entry point for `orvane-daemon`."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Final

import keyring

from orvane.common.banner import show_banner
from orvane.common.clock import SystemMonotonicClock
from orvane.common.log import get_logger
from orvane.common.loopback import LoopbackServer
from orvane.common.shutdown import run_until_signalled
from orvane.glassbox.errors import SelfAuditFailedError
from orvane.glassbox.self_audit import Status
from orvane.kernel.bus import EventBus
from orvane.kernel.keychain import KeyringMasterKeySource, MasterKeySource
from orvane_daemon.api import DaemonApi
from orvane_daemon.apps_refresh import keep_apps_current
from orvane_daemon.auth import load_or_create_client_token
from orvane_daemon.composition import DaemonServices, ServiceDeps, build_services
from orvane_daemon.desktop_approval import ApprovalWindows, NotifySend
from orvane_daemon.doctor import run_audit
from orvane_daemon.polkit import PolkitAuthenticator, own_identity, polkit_installed
from orvane_daemon.speech import open_speech_engines, serve_voice
from orvane_daemon.stack import default_data_dir, home_trash_dir, new_session_id, open_ledger
from orvane_daemon.utterance import refusal
from orvane_daemon.voice import spoken_reply

DEFAULT_HOST: Final = "127.0.0.1"
APPROVAL_WINDOW_ENV: Final = "ORVANE_APPROVAL_WINDOW"
DEFAULT_PORT: Final = 8741

_log = get_logger(__name__)
EXIT_AUDIT_FAILED: Final = 3


@dataclass(frozen=True, slots=True)
class DaemonPaths:
    """Where the daemon reads configuration and keeps its data."""

    config_dir: Path
    home: Path
    applications: Path
    data_dir: Path
    trash: Path


def system_password() -> PolkitAuthenticator | None:
    """The polkit dialog as the strong approval factor, if its policy is installed (ADR 0025).

    Without it, or if this process cannot be identified to polkit, tier 3 and irreversible
    approvals keep the code shown on this terminal.
    """
    pkcheck = polkit_installed()
    if pkcheck is None:
        _log.info("approval.second_factor", factor="code")
        return None
    try:
        identity = own_identity()
    except (OSError, ValueError):
        _log.warning("approval.second_factor_unidentified", factor="code")
        return None
    _log.info("approval.second_factor", factor="system")
    return PolkitAuthenticator(pkcheck, identity)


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
        trash=paths.trash,
        system_auth=await asyncio.to_thread(system_password),
    )
    services, http = build_services(deps)
    services.approval_windows = windows = approval_windows(services, os.environ)
    _log.info("approval.window", available=windows is not None)
    cancelled = await services.gateway.cancel_held()
    if cancelled:
        # Countdowns from the last run were never seen through: nothing irreversible happens.
        _log.info("outbox.cancelled_on_start", actions=cancelled)
    api = DaemonApi(services, token)
    host = os.environ.get("ORVANE_DAEMON_HOST", DEFAULT_HOST)
    port = int(os.environ.get("ORVANE_DAEMON_PORT", str(DEFAULT_PORT)))
    server = LoopbackServer(host, port, api)
    await server.start()
    try:
        await _audit_or_refuse(services, paths.config_dir)
    except SelfAuditFailedError:
        await server.stop()
        bus.close()
        ledger.close()
        raise
    voice = asyncio.create_task(
        serve_voice(
            services,
            partial(open_speech_engines, paths.config_dir, paths.data_dir),
            environ=os.environ,
            clock=SystemMonotonicClock(),
        ),
        name="voice",
    )
    voice.add_done_callback(_report_voice_failure)
    background = {voice}
    if services.app_catalog is not None:
        background.add(asyncio.create_task(keep_apps_current(services.app_catalog), name="apps"))
    try:
        await server.serve_forever()
    finally:
        for task in background:
            task.cancel()
        await asyncio.wait(background)
        await services.gateway.aclose()
        if services.web_reader is not None:
            await services.web_reader.aclose()
        if services.web_searcher is not None:
            await services.web_searcher.aclose()
        if services.cloud_backend is not None:
            await services.cloud_backend.aclose()
        if windows is not None:
            await windows.aclose()
        if http is not None:
            await http.aclose()
        bus.close()
        ledger.close()


def approval_windows(
    services: DaemonServices, environ: Mapping[str, str]
) -> ApprovalWindows | None:
    """Orvane's approval window, when there is a desktop to show it on (ADR 0034).

    `ORVANE_APPROVAL_WINDOW=off` keeps approvals in the terminal only.
    """
    if environ.get(APPROVAL_WINDOW_ENV, "on").lower() == "off":
        return None
    if not (environ.get("WAYLAND_DISPLAY") or environ.get("DISPLAY")):
        return None
    if importlib.util.find_spec("tkinter") is None:
        return None
    return ApprovalWindows(
        services.gateway,
        notifier=NotifySend(),
        describe=lambda err: spoken_reply(refusal(err)),
    )


async def _audit_or_refuse(services: DaemonServices, config_dir: Path) -> None:
    """Run the start-up self-audit; refuse to serve if anything fails (ADR 0024).

    The server is already bound, so its real sockets are inspected; nothing has been served.

    Raises:
        SelfAuditFailedError: A check failed; each failure has been logged with its fix.
    """
    report = await run_audit(
        services, config_dir=config_dir, keychain=services.keychain, full=False
    )
    services.audit_status = report.status
    for finding in report.findings:
        if finding.status in {Status.WARN, Status.FAIL}:
            log = _log.error if finding.status is Status.FAIL else _log.warning
            log("audit.finding", check=finding.check, detail=finding.detail, fix=finding.fix)
    if report.failures:
        raise SelfAuditFailedError("the security self-audit failed")


def _report_voice_failure(task: asyncio.Task[None]) -> None:
    """Voice failing unexpectedly leaves the daemon running; say so when it happens."""
    if not task.cancelled() and (err := task.exception()) is not None:
        _log.error("voice.failed", reason=type(err).__name__)


def main() -> None:
    """CLI entry for `orvane-daemon`; Ctrl-C or SIGTERM shuts it down cleanly."""
    config_dir = Path(os.environ.get("ORVANE_CONFIG", "config")).resolve()
    show_banner(sys.stdout, os.environ)
    token = load_or_create_client_token(keyring)
    try:
        run_until_signalled(
            run(
                DaemonPaths(
                    config_dir=config_dir,
                    home=Path.home(),
                    applications=Path("/usr/share/applications"),
                    data_dir=default_data_dir(),
                    trash=home_trash_dir(Path.home()),
                ),
                token=token,
                master_keys=KeyringMasterKeySource(keyring),
            )
        )
    except SelfAuditFailedError:
        print(  # noqa: T201 - the reason the daemon will not start, for whoever started it
            "orvane-daemon: the security self-audit failed; see the audit.finding errors above "
            "for what to fix, or run `orvane doctor --security`.",
            file=sys.stderr,
        )
        sys.exit(EXIT_AUDIT_FAILED)


if __name__ == "__main__":
    main()
