"""Echo cancellation through PipeWire, so the user can talk over a reply without headphones.

Barge-in hears the user over the reply only if the reply's own sound is removed from the
microphone signal. PipeWire's `module-echo-cancel` does that: it adds a source (the microphone,
with the echo removed) and a sink (the speaker, whose output it cancels). Its nodes are not
PortAudio devices, so the streams are opened on the ALSA "pulse" device with `PULSE_SOURCE` and
`PULSE_SINK` naming them.

If the user already has echo-cancel nodes, they are used and left alone. Otherwise the module
is loaded for as long as the audio process runs, under Orvane's own node names, and exactly the
module loaded here is unloaded afterwards; nothing else in the user's audio setup is changed.
A module left behind by a process that was killed outright is found and reused by the next
start. Without `pactl` or the module, the default devices are used, barge-in relies on its
stricter settings, and a warning recommends headphones (ADR 0014).
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Final

from orvane.common.log import get_logger

PULSE_DEVICE: Final = "pulse"
PULSE_SOURCE_VARIABLE: Final = "PULSE_SOURCE"
PULSE_SINK_VARIABLE: Final = "PULSE_SINK"
SOURCE_NAME: Final = "orvane-echo-cancel-source"
SINK_NAME: Final = "orvane-echo-cancel-sink"
LOAD_ARGUMENTS: Final = (
    "load-module",
    "module-echo-cancel",
    "aec_method=webrtc",
    f"source_name={SOURCE_NAME}",
    f"sink_name={SINK_NAME}",
)
PACTL_TIMEOUT_S: Final = 5.0
"""Listing takes milliseconds; loading starts the canceller, which can take a moment."""
_MARKERS: Final = ("echo-cancel", "echo_cancel")
_MONITOR_SUFFIX: Final = ".monitor"
_NAME_COLUMN: Final = 1
"""`pactl list short` columns are tab-separated: index, name, driver, format, state."""

_log = get_logger(__name__)

Pactl = Callable[[Sequence[str]], Awaitable[str | None]]
"""Runs `pactl` with these arguments; returns its output, or None if it is absent or failed."""


@dataclass(frozen=True, slots=True)
class AudioRoute:
    """Where to open the microphone and speaker.

    Attributes:
        device: The PortAudio device for both streams; None for the defaults.
        environment: Variables to set before opening them, so the device picks the nodes.
        echo_cancelled: Whether the microphone signal has the reply removed.
        software_aec: Whether the audio client should run the in-process NLMS canceller.
    """

    device: str | None
    environment: Mapping[str, str]
    echo_cancelled: bool
    software_aec: bool = False


DEFAULT_ROUTE: Final = AudioRoute(device=None, environment={}, echo_cancelled=False)
SOFTWARE_AEC_ROUTE: Final = AudioRoute(
    device=None, environment={}, echo_cancelled=True, software_aec=True
)


async def run_pactl(arguments: Sequence[str]) -> str | None:
    """Run `pactl` with a fixed argument vector, no shell and a timeout."""
    pactl = shutil.which("pactl")
    if pactl is None:
        return None
    try:
        process = await asyncio.create_subprocess_exec(
            pactl,
            *arguments,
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


@asynccontextmanager
async def echo_cancel_route(pactl: Pactl = run_pactl) -> AsyncIterator[AudioRoute]:
    """Yield a route through echo-cancel nodes, loading PipeWire's module if need be.

    Args:
        pactl: Runs `pactl`; replaced in tests.

    Yields:
        The route to open the streams on: echo-cancelled if at all possible, else the defaults.
    """
    existing = await _find_route(pactl)
    if existing is not None:
        _log.info("audio.echo_cancel", loaded=False)
        yield existing
        return
    module = await _load_module(pactl)
    try:
        route = await _find_route(pactl, own=True) if module is not None else None
        if route is None:
            _log.info(
                "audio.echo_cancel",
                loaded=False,
                mode="software",
                advice="PipeWire unavailable; using in-process NLMS echo cancel",
            )
            yield SOFTWARE_AEC_ROUTE
        else:
            _log.info("audio.echo_cancel", loaded=True, mode="pipewire")
            yield route
    finally:
        if module is not None:
            await _unload_module(pactl, module)


async def _find_route(pactl: Pactl, *, own: bool = False) -> AudioRoute | None:
    """Return a route through echo-cancel nodes, if there is both a source and a sink.

    Both are needed: the canceller removes what is played through its sink, so a reply played
    anywhere else would still reach the microphone. Orvane's own pair is preferred, so its
    source is never matched with another canceller's sink; with `own`, it is the only choice.
    """
    sources = _node_names(await pactl(("list", "short", "sources")))
    sinks = _node_names(await pactl(("list", "short", "sinks")))
    source: str | None
    sink: str | None
    if SOURCE_NAME in sources and SINK_NAME in sinks:
        source, sink = SOURCE_NAME, SINK_NAME
    elif own:
        return None
    else:
        source, sink = _echo_cancel_node(sources), _echo_cancel_node(sinks)
    if source is None or sink is None:
        return None
    return AudioRoute(
        device=PULSE_DEVICE,
        environment={PULSE_SOURCE_VARIABLE: source, PULSE_SINK_VARIABLE: sink},
        echo_cancelled=True,
    )


def _node_names(listing: str | None) -> list[str]:
    """The node names in a `pactl list short` listing, in order."""
    rows = (line.split("\t") for line in (listing or "").splitlines())
    return [fields[_NAME_COLUMN] for fields in rows if len(fields) > _NAME_COLUMN]


def _echo_cancel_node(names: Sequence[str]) -> str | None:
    """Return the first echo-cancel node among `names`, skipping monitors of sinks."""
    for name in names:
        if any(marker in name for marker in _MARKERS) and not name.endswith(_MONITOR_SUFFIX):
            return name
    return None


async def _load_module(pactl: Pactl) -> int | None:
    """Load the echo canceller; return its module index, or None if it did not load."""
    output = await pactl(LOAD_ARGUMENTS)
    if output is None:
        return None
    index = output.strip()
    if not (index.isascii() and index.isdigit()):
        _log.warning("audio.echo_cancel_unexpected_index")
        return None
    return int(index)


async def _unload_module(pactl: Pactl, module: int) -> None:
    if await pactl(("unload-module", str(module))) is None:
        _log.warning("audio.echo_cancel_unload_failed", module=module)
