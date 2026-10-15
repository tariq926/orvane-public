"""Routing through PipeWire's echo-cancel source and sink, when the user has loaded them.

Barge-in hears the user over the reply only if the reply's own sound is removed from the
microphone signal. PipeWire's `module-echo-cancel` does that, but its nodes are not PortAudio
devices: PortAudio reaches them through the ALSA "pulse" device, which honours the
`PULSE_SOURCE` and `PULSE_SINK` variables. So the nodes are found with `pactl`, and the streams
are opened on "pulse" with those variables set. Without them the default devices are used,
barge-in relies on its stricter threshold, and headphones are recommended (ADR 0014).
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Final

from orvane.common.log import get_logger

PULSE_DEVICE: Final = "pulse"
PULSE_SOURCE_VARIABLE: Final = "PULSE_SOURCE"
PULSE_SINK_VARIABLE: Final = "PULSE_SINK"
PACTL_TIMEOUT_S: Final = 2.0
_MARKERS: Final = ("echo-cancel", "echo_cancel")
_MONITOR_SUFFIX: Final = ".monitor"
_NAME_COLUMN: Final = 1
"""`pactl list short` columns are tab-separated: index, name, driver, format, state."""

_log = get_logger(__name__)

ListNodes = Callable[[str], Awaitable[str | None]]
"""Returns `pactl list short <kind>` output for "sources" or "sinks", or None if unavailable."""


@dataclass(frozen=True, slots=True)
class AudioRoute:
    """Where to open the microphone and speaker.

    Attributes:
        device: The PortAudio device for both streams; None for the defaults.
        environment: Variables to set before opening them, so the device picks the nodes.
        echo_cancelled: Whether the microphone signal has the reply removed.
    """

    device: str | None
    environment: Mapping[str, str]
    echo_cancelled: bool


DEFAULT_ROUTE: Final = AudioRoute(device=None, environment={}, echo_cancelled=False)


async def find_route(list_nodes: ListNodes | None = None) -> AudioRoute:
    """Prefer PipeWire's echo-cancel nodes; otherwise the default devices, with a warning.

    Both nodes are needed: the canceller removes what is played through its sink, so a reply
    played anywhere else would still reach the microphone.

    Args:
        list_nodes: Lists audio nodes; `pactl` unless replaced in tests.

    Returns:
        The route to open the streams on.
    """
    lister = _pactl_nodes if list_nodes is None else list_nodes
    source = _echo_cancel_node(await lister("sources"))
    sink = _echo_cancel_node(await lister("sinks"))
    if source is None or sink is None:
        _log.warning("audio.no_echo_cancel", advice="use headphones to talk over replies")
        return DEFAULT_ROUTE
    _log.info("audio.echo_cancel")
    return AudioRoute(
        device=PULSE_DEVICE,
        environment={PULSE_SOURCE_VARIABLE: source, PULSE_SINK_VARIABLE: sink},
        echo_cancelled=True,
    )


def _echo_cancel_node(listing: str | None) -> str | None:
    """Return the first echo-cancel node name in a `pactl list short` listing."""
    for line in (listing or "").splitlines():
        fields = line.split("\t")
        if len(fields) <= _NAME_COLUMN:
            continue
        name = fields[_NAME_COLUMN]
        if any(marker in name for marker in _MARKERS) and not name.endswith(_MONITOR_SUFFIX):
            return name
    return None


async def _pactl_nodes(kind: str) -> str | None:
    """Run `pactl list short <kind>` with a fixed argument vector, no shell and a timeout."""
    pactl = shutil.which("pactl")
    if pactl is None:
        return None
    try:
        process = await asyncio.create_subprocess_exec(
            pactl,
            "list",
            "short",
            kind,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None
    try:
        async with asyncio.timeout(PACTL_TIMEOUT_S):
            output, _ = await process.communicate()
    except TimeoutError:
        process.kill()
        await process.wait()
        return None
    if process.returncode != 0:
        return None
    return output.decode("utf-8", errors="replace")
