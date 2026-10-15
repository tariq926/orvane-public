"""Finding PipeWire's echo-cancel nodes, and falling back to the defaults without them."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from orvane_audio import echo_cancel
from orvane_audio.echo_cancel import (
    DEFAULT_ROUTE,
    PULSE_DEVICE,
    PULSE_SINK_VARIABLE,
    PULSE_SOURCE_VARIABLE,
    ListNodes,
    find_route,
)

SOURCES = (
    "48\talsa_input.pci-0000_00_1f.3.analog-stereo\tPipeWire\ts32le 2ch 48000Hz\tSUSPENDED\n"
    "51\techo-cancel-sink.monitor\tPipeWire\tfloat32le 1ch 48000Hz\tIDLE\n"
    "52\techo-cancel-source\tPipeWire\tfloat32le 1ch 48000Hz\tIDLE\n"
)
SINKS = (
    "47\talsa_output.pci-0000_00_1f.3.analog-stereo\tPipeWire\ts32le 2ch 48000Hz\tIDLE\n"
    "50\techo-cancel-sink\tPipeWire\tfloat32le 1ch 48000Hz\tIDLE\n"
)
SLEEP = shutil.which("sleep")
PLAIN_SOURCES = "48\talsa_input.pci-0000_00_1f.3.analog-stereo\tPipeWire\ts32le\tIDLE\n"
PLAIN_SINKS = "47\talsa_output.pci-0000_00_1f.3.analog-stereo\tPipeWire\ts32le\tIDLE\n"


def _lister(**listings: str | None) -> ListNodes:
    async def list_nodes(kind: str) -> str | None:
        return listings[kind]

    return list_nodes


async def test_echo_cancel_nodes_are_used_through_the_pulse_device() -> None:
    route = await find_route(_lister(sources=SOURCES, sinks=SINKS))

    assert route.device == PULSE_DEVICE
    assert route.echo_cancelled
    assert dict(route.environment) == {
        PULSE_SOURCE_VARIABLE: "echo-cancel-source",
        PULSE_SINK_VARIABLE: "echo-cancel-sink",
    }


async def test_underscore_named_nodes_from_older_modules_are_found() -> None:
    route = await find_route(
        _lister(
            sources="3\tmic_echo_cancel\tmodule-echo-cancel.c\ts16le\tIDLE\n",
            sinks="4\tspeaker_echo_cancel\tmodule-echo-cancel.c\ts16le\tIDLE\n",
        )
    )

    assert route.environment[PULSE_SOURCE_VARIABLE] == "mic_echo_cancel"


@pytest.mark.parametrize(
    ("sources", "sinks"),
    [
        (PLAIN_SOURCES, PLAIN_SINKS),
        (SOURCES, PLAIN_SINKS),
        (PLAIN_SOURCES, SINKS),
        ("51\techo-cancel-sink.monitor\tPipeWire\tf32\tIDLE\n", SINKS),
        (None, None),
        ("", ""),
        ("garbage without tabs\n\n", "x"),
    ],
)
async def test_without_both_nodes_the_defaults_are_used_with_a_warning(
    sources: str | None, sinks: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    route = await find_route(_lister(sources=sources, sinks=sinks))

    assert route == DEFAULT_ROUTE
    assert "headphones" in caplog.text


async def test_without_pactl_the_defaults_are_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(echo_cancel.shutil, "which", lambda _name: None)

    assert await find_route() == DEFAULT_ROUTE


def _install_pactl(directory: Path, script: str) -> None:
    pactl = directory / "pactl"
    pactl.write_text("#!/bin/sh\n" + script)
    pactl.chmod(0o700)


@pytest.fixture
def pactl_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PATH", str(tmp_path))
    return tmp_path


async def test_pactl_is_asked_for_both_kinds_of_node(pactl_dir: Path) -> None:
    _install_pactl(
        pactl_dir,
        'test "$1 $2" = "list short" || exit 9\n'
        'if [ "$3" = sources ]; then printf "52\\techo-cancel-source\\tPW\\n"; fi\n'
        'if [ "$3" = sinks ]; then printf "50\\techo-cancel-sink\\tPW\\n"; fi\n',
    )

    route = await find_route()

    assert route.echo_cancelled
    assert route.environment[PULSE_SINK_VARIABLE] == "echo-cancel-sink"


async def test_a_failing_pactl_means_the_defaults(pactl_dir: Path) -> None:
    _install_pactl(
        pactl_dir, 'printf "52\\techo-cancel-source\\tPipeWire\\tf32\\tIDLE\\n"\nexit 1\n'
    )

    assert await find_route() == DEFAULT_ROUTE


async def test_a_pactl_that_hangs_is_abandoned_after_the_timeout(
    pactl_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_pactl(pactl_dir, f"exec {SLEEP} 30\n")
    monkeypatch.setattr(echo_cancel, "PACTL_TIMEOUT_S", 0.1)

    async with asyncio.timeout(5):
        assert await find_route() == DEFAULT_ROUTE


async def test_a_pactl_that_cannot_run_means_the_defaults(pactl_dir: Path) -> None:
    pactl = pactl_dir / "pactl"
    pactl.write_text("#!/nonexistent/interpreter\n")
    pactl.chmod(0o700)

    assert await find_route() == DEFAULT_ROUTE
