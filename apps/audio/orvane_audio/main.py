"""Entry point for `orvane-audio`, the audio process (ADR 0009, ADR 0014).

It verifies and loads the voice activity model, then serves the daemon's voice socket for as
long as it runs: when the daemon is not up yet, restarts or drops the connection, it reconnects
with a capped backoff. The microphone and speaker are open only while connected, so nothing is
captured when there is no daemon to hear it. Failures of its own (no model, no device, a
failing detector) end it with a nonzero status instead.

While it runs it keeps PipeWire's echo canceller in place, so replies played through the
speakers do not interrupt themselves, shows the conversation in its terminal (split-screen
portrait and chat when the window is wide enough, otherwise plain text), and listens for
push-to-talk and stop keys (ADR 0016).
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Final, NoReturn, TextIO

from orvane.common.banner import show_banner
from orvane.common.log import get_logger
from orvane.common.shutdown import run_until_signalled
from orvane.models.errors import ModelSupplyError
from orvane.models.manifest import MANIFEST_FILENAME, load_manifest
from orvane.models.store import MODELS_DIRNAME, ModelStore
from orvane.voice.errors import (
    ConnectionClosedError,
    PeerNotTrustedError,
    ProtocolError,
    TransportError,
    VoiceError,
)
from orvane.voice.transport import close_connection, connect_to_daemon, voice_directory
from orvane_audio.aec_devices import AecMicrophone, AecSpeaker
from orvane_audio.client import AudioClient, AudioDevices
from orvane_audio.devices import SoundDeviceMicrophone, SoundDevicePlayer
from orvane_audio.display import ConsoleWriter, TerminalDisplay
from orvane_audio.echo_cancel import AudioRoute, echo_cancel_route
from orvane_audio.endpoint import endpoint_config
from orvane_audio.mouth import MouthSpeaker
from orvane_audio.session_view import SessionView, open_session_view
from orvane_audio.shortcuts import MicMode, mic_mode, open_shortcuts
from orvane_audio.software_aec import SoftwareEchoCanceller
from orvane_audio.vad import SILERO_MODEL_ID, SileroVad
from orvane_daemon.stack import default_data_dir

RECONNECT_FIRST_S: Final = 1.0
RECONNECT_MAX_S: Final = 10.0
EXIT_FAILED: Final = 1

_log = get_logger(__name__)

Connect = Callable[[Path], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]
OpenDevices = Callable[[], AbstractAsyncContextManager[AudioDevices]]
Sleep = Callable[[float], Awaitable[None]]


async def serve_forever(
    client: AudioClient,
    directory: Path,
    open_devices: OpenDevices,
    *,
    connect: Connect = connect_to_daemon,
    sleep: Sleep = asyncio.sleep,
) -> NoReturn:
    """Keep `client` connected to the daemon's voice socket in `directory`.

    Each connection gets freshly opened devices from `open_devices`, closed when it ends.

    The backoff doubles from `RECONNECT_FIRST_S` to `RECONNECT_MAX_S` while connecting fails,
    and starts over after a connection that was served.

    Raises:
        VoiceError: The client failed for a reason a reconnect cannot fix.
    """
    delay = RECONNECT_FIRST_S
    while True:
        if await _connect_and_serve(client, directory, open_devices, connect):
            delay = RECONNECT_FIRST_S
        await sleep(delay)
        delay = min(delay * 2, RECONNECT_MAX_S)


async def _connect_and_serve(
    client: AudioClient, directory: Path, open_devices: OpenDevices, connect: Connect
) -> bool:
    """Serve one connection; return whether one was made."""
    try:
        reader, writer = await connect(directory)
    except PeerNotTrustedError:
        _log.error("audio.untrusted_daemon")
        return False
    except TransportError:
        _log.info("audio.daemon_not_serving")
        return False
    _log.info("audio.connected")
    try:
        async with open_devices() as devices:
            await client.serve(reader, writer, devices)
    except (ConnectionClosedError, ProtocolError) as err:
        _log.info("audio.disconnected", reason=type(err).__name__)
    finally:
        await close_connection(writer)
    return True


async def run(
    *,
    config_dir: Path,
    data_dir: Path,
    environ: MutableMapping[str, str],
    console: TextIO,
) -> NoReturn:
    """Load the detector, open the devices and serve the daemon until stopped.

    Args:
        config_dir: Holds the model manifest.
        data_dir: Holds the model store, under `models/`.
        environ: The process environment: read for the runtime directory, and given the
            echo-cancel routing variables before any audio device is opened.
        console: Where the conversation is shown as text.

    Raises:
        VoiceError: The model, the devices or the detector failed.
        ModelSupplyError: The voice activity model is missing or fails verification.
    """
    directory = voice_directory(environ)
    detector = await asyncio.to_thread(_load_detector, config_dir, data_dir)
    async with echo_cancel_route() as route:
        environ.update(route.environment)

        @asynccontextmanager
        async def open_devices() -> AsyncIterator[AudioDevices]:
            async with (
                SoundDeviceMicrophone(device=route.device) as microphone,
                SoundDevicePlayer(device=route.device) as speaker,
            ):
                if route.software_aec:
                    canceller = SoftwareEchoCanceller()
                    yield AudioDevices(
                        AecMicrophone(microphone, canceller),
                        AecSpeaker(speaker, canceller),
                    )
                else:
                    yield AudioDevices(microphone, speaker)

        mode = mic_mode(dict(environ))
        # Open-mic does not need GlobalShortcuts; binding them on KDE steals keys for typing.
        shortcut_env = dict(environ)
        if mode is MicMode.OPEN and shortcut_env.get("ORVANE_SHORTCUTS", "auto") == "auto":
            shortcut_env["ORVANE_SHORTCUTS"] = "terminal"
        async with open_shortcuts(stdin=sys.stdin, environ=shortcut_env) as shortcuts:
            if mode is MicMode.PTT and shortcuts is None:
                _log.warning(
                    "audio.ptt_without_keys",
                    advice="falling back to open mic; ambient speech may start turns",
                )
                mode = MicMode.OPEN
            with ConsoleWriter(console) as writer:
                view = open_session_view(console, writer.write, environ)
                try:
                    if view is None:
                        show_banner(console, environ)
                        _announce(
                            console,
                            mode=mode,
                            data_dir=data_dir,
                            has_keys=shortcuts is not None,
                            route=route,
                        )
                        display: TerminalDisplay | SessionView = TerminalDisplay(
                            writer.write, live=console.isatty(), width=_columns
                        )
                        devices_for = open_devices
                    else:
                        # Cursor (and many IDEs) merge stderr into the same panel as
                        # stdout; JSON log lines would punch holes in the portrait.
                        _divert_logs_to_file(data_dir)
                        _log.info(
                            "audio.ready",
                            mode=mode.value,
                            data_dir=str(data_dir),
                            keys=shortcuts is not None,
                            display="session_view",
                            echo_cancel=_echo_cancel_label(route),
                        )
                        display = view

                        @asynccontextmanager
                        async def devices_for() -> AsyncIterator[AudioDevices]:
                            async with open_devices() as devices:
                                yield AudioDevices(
                                    devices.microphone,
                                    MouthSpeaker(
                                        devices.speaker,
                                        frames=view.mouth_frames,
                                        on_opening=view.set_opening,
                                        on_playback_end=view.playback_ended,
                                    ),
                                )

                    client = AudioClient(
                        detector,
                        config=endpoint_config(
                            echo_cancelled=route.echo_cancelled,
                            open_mic=mode is MicMode.OPEN,
                        ),
                        display=display,
                        mode=mode,
                        shortcuts=shortcuts,
                    )
                    await serve_forever(client, directory, devices_for)
                finally:
                    if view is not None:
                        view.close()


def _columns() -> int:
    return shutil.get_terminal_size().columns


def _divert_logs_to_file(data_dir: Path) -> None:
    """Send structured logs to a file so they cannot corrupt the alternate-screen UI."""
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(log_dir / "orvane-audio.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def _echo_cancel_label(route: AudioRoute) -> str:
    """Short label for logs and the ready line: how speaker echo is kept out of the mic."""
    if not route.echo_cancelled:
        return "off"
    if route.software_aec:
        return "software"
    return "pipewire"


def _announce(
    console: TextIO,
    *,
    mode: MicMode,
    data_dir: Path,
    has_keys: bool,
    route: AudioRoute,
) -> None:
    """Tell the operator how to talk; INFO logs alone are easy to miss in a quiet terminal."""
    if mode is MicMode.PTT and has_keys:
        how = "focus this terminal, press Space to start, talk, Space again to send; Esc stops"
    elif mode is MicMode.PTT:
        how = "push-to-talk has no keys; set ORVANE_MIC_MODE=open or ORVANE_SHORTCUTS=terminal"
    else:
        how = "open mic — speak and pause; Esc stops if keys are bound"
    echo = _echo_cancel_label(route)
    echo_hint = (
        "echo cancel on (speakers OK)"
        if echo != "off"
        else "no echo cancel — use headphones on speakers"
    )
    line = f"orvane-audio ready ({mode.value}): {how}\n  {echo_hint}\n"
    console.write(line)
    console.flush()
    _log.info(
        "audio.ready",
        mode=mode.value,
        data_dir=str(data_dir),
        keys=has_keys,
        echo_cancel=echo,
    )


def _load_detector(config_dir: Path, data_dir: Path) -> SileroVad:
    store = ModelStore(data_dir / MODELS_DIRNAME, load_manifest(config_dir / MANIFEST_FILENAME))
    return SileroVad.load(store.verify(SILERO_MODEL_ID))


def _configure_logging() -> None:
    """Show structured INFO events on stderr (default root level hides them)."""
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    else:
        root.setLevel(logging.INFO)


def main() -> None:
    """CLI entry for `orvane-audio`; Ctrl-C or SIGTERM shuts it down cleanly."""
    _configure_logging()
    config_dir = Path(os.environ.get("ORVANE_CONFIG", "config")).resolve()
    data_dir = default_data_dir()
    try:
        run_until_signalled(
            run(
                config_dir=config_dir,
                data_dir=data_dir,
                environ=os.environ,
                console=sys.stdout,
            )
        )
    except (VoiceError, ModelSupplyError) as err:
        _log.error(
            "audio.failed",
            reason=type(err).__name__,
            data_dir=str(data_dir),
            advice=f"orvane models download {SILERO_MODEL_ID}",
        )
        sys.exit(EXIT_FAILED)


if __name__ == "__main__":
    main()
