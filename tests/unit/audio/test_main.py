"""The audio process's reconnect loop and model loading."""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fakes.model_files import SHIPPED_MANIFEST

from orvane.models.errors import ModelSupplyError
from orvane.models.manifest import MANIFEST_FILENAME
from orvane.voice.errors import (
    ConnectionClosedError,
    PeerNotTrustedError,
    ProtocolError,
    TransportError,
)
from orvane_audio import main
from orvane_audio.errors import AudioDeviceError
from orvane_audio.main import RECONNECT_FIRST_S, RECONNECT_MAX_S, serve_forever

_DIRECTORY = Path("/run/user/1000/orvane")


class _ScriptEndedError(Exception):
    """Ends `serve_forever` after a set number of waits."""


class _Script:
    """Connects or fails as scripted; records every backoff and close."""

    def __init__(
        self, outcomes: list[BaseException | None], *, serve_error: Exception | None = None
    ) -> None:
        self.outcomes = outcomes
        self.waits: list[float] = []
        self.serve_error = serve_error
        self.served = 0
        self.closed = 0
        self.devices_open = 0
        self.devices_opened = 0

    async def connect(self, directory: Path) -> tuple[Any, Any]:
        assert directory == _DIRECTORY
        outcome = self.outcomes.pop(0)
        if outcome is not None:
            raise outcome
        script = self

        class Writer:
            def close(self) -> None:
                script.closed += 1

            async def wait_closed(self) -> None:
                return None

        return object(), Writer()

    async def serve(self, _reader: object, _writer: object, devices: object) -> None:
        assert devices == "devices"
        assert self.devices_open == 1
        self.served += 1
        if self.serve_error is not None:
            raise self.serve_error

    @asynccontextmanager
    async def open_devices(self) -> AsyncIterator[Any]:
        self.devices_open += 1
        self.devices_opened += 1
        try:
            yield "devices"
        finally:
            self.devices_open -= 1

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        if not self.outcomes:
            raise _ScriptEndedError


async def _run(script: _Script) -> None:
    with pytest.raises(_ScriptEndedError):
        await serve_forever(
            script, _DIRECTORY, script.open_devices, connect=script.connect, sleep=script.sleep
        )


async def test_the_backoff_doubles_while_the_daemon_is_down_and_is_capped() -> None:
    script = _Script([TransportError("not served")] * 7)

    await _run(script)

    assert script.waits == [1.0, 2.0, 4.0, 8.0, 10.0, 10.0, 10.0]
    assert script.devices_opened == 0
    assert script.waits[0] == RECONNECT_FIRST_S
    assert max(script.waits) == RECONNECT_MAX_S


async def test_a_served_connection_starts_the_backoff_over() -> None:
    script = _Script(
        [TransportError("x"), TransportError("x"), TransportError("x"), None, TransportError("x")],
        serve_error=ConnectionClosedError("bye"),
    )

    await _run(script)

    assert script.waits == [1.0, 2.0, 4.0, 1.0, 2.0]
    assert script.served == 1
    assert script.closed == 1


@pytest.mark.parametrize("error", [ConnectionClosedError("bye"), ProtocolError("bad")])
async def test_a_lost_or_garbled_connection_is_closed_and_retried(error: Exception) -> None:
    script = _Script([None, None], serve_error=error)

    await _run(script)

    assert script.served == 2
    assert script.closed == 2
    assert script.devices_opened == 2
    assert script.devices_open == 0


async def test_an_untrusted_daemon_is_never_served_and_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    script = _Script([PeerNotTrustedError("other user")])

    await _run(script)

    assert script.served == 0
    assert "audio.untrusted_daemon" in caplog.text


async def test_a_failure_of_the_audio_process_itself_ends_the_loop() -> None:
    script = _Script([None, None], serve_error=AudioDeviceError("gone"))

    with pytest.raises(AudioDeviceError):
        await serve_forever(
            script, _DIRECTORY, script.open_devices, connect=script.connect, sleep=script.sleep
        )
    assert script.closed == 1


async def test_run_refuses_to_start_without_the_verified_model(tmp_path: Path) -> None:
    config = tmp_path / "config"
    config.mkdir()
    (config / MANIFEST_FILENAME).write_bytes(SHIPPED_MANIFEST.read_bytes())

    with pytest.raises(ModelSupplyError):
        await main.run(
            config_dir=config,
            data_dir=tmp_path / "data",
            environ={"XDG_RUNTIME_DIR": str(tmp_path)},
            console=io.StringIO(),
        )


def test_main_exits_nonzero_on_its_own_failures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("ORVANE_DATA", str(tmp_path))
    monkeypatch.setenv("ORVANE_CONFIG", str(SHIPPED_MANIFEST.parent))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    with pytest.raises(SystemExit) as exited:
        main.main()

    assert exited.value.code == main.EXIT_FAILED
    assert "audio.failed" in caplog.text


def test_main_without_a_runtime_directory_exits_nonzero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)

    with pytest.raises(SystemExit) as exited:
        main.main()

    assert exited.value.code == main.EXIT_FAILED
