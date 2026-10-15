"""Echo cancellation through PipeWire: using, loading and unloading `module-echo-cancel`."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Sequence
from pathlib import Path

import pytest

from orvane_audio import echo_cancel
from orvane_audio.echo_cancel import (
    DEFAULT_ROUTE,
    LOAD_ARGUMENTS,
    PULSE_DEVICE,
    PULSE_SINK_VARIABLE,
    PULSE_SOURCE_VARIABLE,
    SINK_NAME,
    SOURCE_NAME,
    AudioRoute,
    echo_cancel_route,
    run_pactl,
)

HARDWARE_SOURCES = (
    "48\talsa_input.pci-0000_00_1f.3.analog-stereo\tPipeWire\ts32le 2ch 48000Hz\tSUSPENDED\n"
)
HARDWARE_SINKS = "47\talsa_output.pci-0000_00_1f.3.analog-stereo\tPipeWire\ts32le 2ch\tIDLE\n"
USER_SOURCES = HARDWARE_SOURCES + (
    "51\techo-cancel-sink.monitor\tPipeWire\tfloat32le 1ch 48000Hz\tIDLE\n"
    "52\techo-cancel-source\tPipeWire\tfloat32le 1ch 48000Hz\tIDLE\n"
)
USER_SINKS = HARDWARE_SINKS + "50\techo-cancel-sink\tPipeWire\tfloat32le 1ch 48000Hz\tIDLE\n"
SLEEP = shutil.which("sleep")


class FakePactl:
    """A PipeWire with hardware nodes; loading the echo canceller adds its nodes."""

    def __init__(
        self,
        *,
        sources: str | None = HARDWARE_SOURCES,
        sinks: str | None = HARDWARE_SINKS,
        load_output: str | None = "536870913\n",
        load_creates_nodes: bool = True,
        unload_works: bool = True,
    ) -> None:
        self.sources = sources
        self.sinks = sinks
        self.load_output = load_output
        self.load_creates_nodes = load_creates_nodes
        self.unload_works = unload_works
        self.calls: list[tuple[str, ...]] = []

    async def __call__(self, arguments: Sequence[str]) -> str | None:
        call = tuple(arguments)
        self.calls.append(call)
        if call == ("list", "short", "sources"):
            return self.sources
        if call == ("list", "short", "sinks"):
            return self.sinks
        if call == LOAD_ARGUMENTS:
            if self.load_output is not None and self.load_creates_nodes:
                self.sources = (self.sources or "") + f"60\t{SOURCE_NAME}\tPipeWire\tf32\tIDLE\n"
                self.sinks = (self.sinks or "") + f"61\t{SINK_NAME}\tPipeWire\tf32\tIDLE\n"
            return self.load_output
        if call[0] == "unload-module":
            return "" if self.unload_works else None
        raise AssertionError(f"unexpected pactl call {call}")

    @property
    def loads(self) -> int:
        return self.calls.count(LOAD_ARGUMENTS)

    @property
    def unloads(self) -> list[tuple[str, ...]]:
        return [call for call in self.calls if call[0] == "unload-module"]


async def _route(pactl: FakePactl) -> AudioRoute:
    async with echo_cancel_route(pactl) as route:
        return route


# Using what is there


async def test_existing_echo_cancel_nodes_are_used_and_left_alone() -> None:
    pactl = FakePactl(sources=USER_SOURCES, sinks=USER_SINKS)

    route = await _route(pactl)

    assert route == AudioRoute(
        device=PULSE_DEVICE,
        environment={
            PULSE_SOURCE_VARIABLE: "echo-cancel-source",
            PULSE_SINK_VARIABLE: "echo-cancel-sink",
        },
        echo_cancelled=True,
    )
    assert pactl.loads == 0
    assert pactl.unloads == []


async def test_underscore_named_nodes_from_older_modules_are_used() -> None:
    pactl = FakePactl(
        sources="3\tmic_echo_cancel\tmodule-echo-cancel.c\ts16le\tIDLE\n",
        sinks="4\tspeaker_echo_cancel\tmodule-echo-cancel.c\ts16le\tIDLE\n",
    )

    route = await _route(pactl)

    assert route.environment[PULSE_SOURCE_VARIABLE] == "mic_echo_cancel"
    assert pactl.loads == 0


async def test_orvanes_own_pair_is_preferred_over_another_cancellers_nodes() -> None:
    pactl = FakePactl(
        sources=USER_SOURCES + f"60\t{SOURCE_NAME}\tPipeWire\tf32\tIDLE\n",
        sinks=f"61\t{SINK_NAME}\tPipeWire\tf32\tIDLE\n" + USER_SINKS,
    )

    route = await _route(pactl)

    assert dict(route.environment) == {
        PULSE_SOURCE_VARIABLE: SOURCE_NAME,
        PULSE_SINK_VARIABLE: SINK_NAME,
    }
    assert pactl.loads == 0
    assert pactl.unloads == []


# Loading the module


async def test_without_echo_cancel_nodes_the_module_is_loaded_then_unloaded() -> None:
    pactl = FakePactl()

    async with echo_cancel_route(pactl) as route:
        assert pactl.unloads == []

    assert route.echo_cancelled
    assert dict(route.environment) == {
        PULSE_SOURCE_VARIABLE: SOURCE_NAME,
        PULSE_SINK_VARIABLE: SINK_NAME,
    }
    assert pactl.loads == 1
    assert pactl.unloads == [("unload-module", "536870913")]


async def test_the_module_is_unloaded_even_when_the_body_fails() -> None:
    pactl = FakePactl()

    with pytest.raises(asyncio.CancelledError):
        async with echo_cancel_route(pactl):
            raise asyncio.CancelledError

    assert pactl.unloads == [("unload-module", "536870913")]


@pytest.mark.parametrize(
    ("sources", "sinks"),
    [
        (USER_SOURCES, HARDWARE_SINKS),
        (HARDWARE_SOURCES, USER_SINKS),
        ("51\techo-cancel-sink.monitor\tPipeWire\tf32\tIDLE\n", USER_SINKS),
        (None, None),
        ("", ""),
        ("garbage without tabs\n\n", "x"),
    ],
)
async def test_half_a_canceller_is_not_used_so_the_module_is_loaded(
    sources: str | None, sinks: str | None
) -> None:
    pactl = FakePactl(sources=sources, sinks=sinks)

    route = await _route(pactl)

    assert route.environment[PULSE_SINK_VARIABLE] == SINK_NAME
    assert pactl.loads == 1


# Falling back to the defaults


@pytest.mark.parametrize(
    "pactl",
    [
        FakePactl(load_output=None),
        FakePactl(load_output="Failure: Module initialization failed\n"),
        FakePactl(load_output="\u00b2\n"),
    ],
    ids=["load fails", "load says nothing usable", "non-ascii digit"],
)
async def test_when_the_module_cannot_be_loaded_the_defaults_are_used_with_a_warning(
    pactl: FakePactl, caplog: pytest.LogCaptureFixture
) -> None:
    route = await _route(pactl)

    assert route == DEFAULT_ROUTE
    assert "headphones" in caplog.text
    assert pactl.unloads == []


async def test_a_module_that_loads_without_nodes_is_unloaded_and_the_defaults_used(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pactl = FakePactl(load_creates_nodes=False)

    route = await _route(pactl)

    assert route == DEFAULT_ROUTE
    assert "headphones" in caplog.text
    assert pactl.unloads == [("unload-module", "536870913")]


async def test_a_failed_unload_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    pactl = FakePactl(unload_works=False)

    await _route(pactl)

    assert "audio.echo_cancel_unload_failed" in caplog.text


# Running pactl


def _install_pactl(directory: Path, script: str) -> None:
    pactl = directory / "pactl"
    pactl.write_text("#!/bin/sh\n" + script)
    pactl.chmod(0o700)


@pytest.fixture
def pactl_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PATH", str(tmp_path))
    return tmp_path


async def test_pactl_gets_exactly_the_arguments_and_its_output_is_returned(
    pactl_dir: Path,
) -> None:
    _install_pactl(pactl_dir, 'test "$#" = 3 || exit 9\nprintf "%s|" "$@"\n')

    assert await run_pactl(("list", "short", "a b;$(x)")) == "list|short|a b;$(x)|"


async def test_without_pactl_nothing_is_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(echo_cancel.shutil, "which", lambda _name: None)

    assert await run_pactl(("list", "short", "sinks")) is None


async def test_a_failing_pactl_returns_nothing(pactl_dir: Path) -> None:
    _install_pactl(pactl_dir, 'printf "52\\techo-cancel-source\\n"\nexit 1\n')

    assert await run_pactl(("list", "short", "sources")) is None


async def test_a_pactl_that_hangs_is_abandoned_after_the_timeout(
    pactl_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_pactl(pactl_dir, f"exec {SLEEP} 30\n")
    monkeypatch.setattr(echo_cancel, "PACTL_TIMEOUT_S", 0.1)

    async with asyncio.timeout(5):
        assert await run_pactl(("list", "short", "sources")) is None


async def test_a_pactl_that_cannot_run_returns_nothing(pactl_dir: Path) -> None:
    pactl = pactl_dir / "pactl"
    pactl.write_text("#!/nonexistent/interpreter\n")
    pactl.chmod(0o700)

    assert await run_pactl(("list", "short", "sources")) is None


async def test_the_real_pactl_path_loads_and_unloads_through_scripts(pactl_dir: Path) -> None:
    log = pactl_dir / "calls"
    _install_pactl(
        pactl_dir,
        f'echo "$*" >> "{log}"\n'
        'case "$1 $3" in\n'
        f'  "list sources") [ -e "{pactl_dir}/loaded" ] && '
        f'printf "60\\t{SOURCE_NAME}\\tPW\\n" ;;\n'
        f'  "list sinks") [ -e "{pactl_dir}/loaded" ] && printf "61\\t{SINK_NAME}\\tPW\\n" ;;\n'
        f'  "load-module "*) : > "{pactl_dir}/loaded"; echo 7 ;;\n'
        "esac\n"
        "exit 0\n",
    )

    async with echo_cancel_route() as route:
        assert route.environment[PULSE_SOURCE_VARIABLE] == SOURCE_NAME

    assert log.read_text().splitlines()[-1] == "unload-module 7"
