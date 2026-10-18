"""The second methods: volume through `wpctl`, apps through `gio launch` (U4 ladder)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest

from orvane.action.adapters import GioAppLauncher, WirePlumberVolumeControl, parse_wpctl_volume


class _Commands:
    """Records each argv and answers `get-volume` with `volume`."""

    def __init__(self, volume: str = "Volume: 0.45\n") -> None:
        self.volume = volume
        self.argvs: list[list[str]] = []

    def output(self, argv: Sequence[str], **_options: object) -> str:
        self.argvs.append(list(argv))
        return self.volume

    def run(self, argv: Sequence[str], **_options: object) -> None:
        self.argvs.append(list(argv))


@pytest.mark.parametrize(
    ("output", "level", "muted"),
    [
        ("Volume: 0.45\n", 45, False),
        ("Volume: 0.82 [MUTED]\n", 82, True),
        ("Volume: 1.30\n", 100, False),
        ("Volume: 0.00\n", 0, False),
        ("Volume: 0.335\n", 34, False),
    ],
)
def test_wpctl_output_is_read_as_a_whole_percent(output: str, level: int, muted: bool) -> None:
    assert parse_wpctl_volume(output) == (level, muted)


@pytest.mark.parametrize("output", ["", "Volume:", "Volume: loud", "error: no such node"])
def test_unreadable_wpctl_output_is_an_error(output: str) -> None:
    with pytest.raises(OSError, match="wpctl"):
        parse_wpctl_volume(output)


def test_wpctl_sets_an_exact_level_on_the_default_sink() -> None:
    commands = _Commands()
    mixer = WirePlumberVolumeControl(output=commands.output, run=commands.run)

    mixer.set_percent(40)

    assert commands.argvs == [["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "0.40"]]


def test_wpctl_reads_a_muted_sink_as_silent() -> None:
    mixer = WirePlumberVolumeControl(output=_Commands("Volume: 0.60 [MUTED]\n").output)

    assert mixer.get_percent() == 0
    assert mixer.is_muted()


def test_unmuting_through_wpctl_restores_the_last_audible_level() -> None:
    commands = _Commands("Volume: 0.60\n")
    mixer = WirePlumberVolumeControl(output=commands.output, run=commands.run)

    mixer.set_muted(True)
    mixer.set_muted(False)

    assert ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"] in commands.argvs
    assert commands.argvs[-2:] == [
        ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"],
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "0.60"],
    ]


def test_gio_launches_the_resolved_desktop_file(tmp_path: Path) -> None:
    desktop = tmp_path / "firefox-esr.desktop"
    desktop.write_text("[Desktop Entry]\nType=Application\nName=Firefox\nExec=firefox-esr %u\n")
    commands = _Commands()

    receipt = GioAppLauncher(tmp_path, run=commands.run, systemd_run=None).launch("firefox-esr")

    assert commands.argvs == [["gio", "launch", str(desktop)]]
    assert receipt.programs == frozenset({"firefox-esr"})


def test_gio_refuses_an_app_with_no_desktop_entry(tmp_path: Path) -> None:
    commands = _Commands()

    with pytest.raises(FileNotFoundError):
        GioAppLauncher(tmp_path, run=commands.run, systemd_run=None).launch(
            "no-such-app-anywhere-zz"
        )
    assert commands.argvs == []


def test_gio_launches_in_its_own_scope_too(tmp_path: Path) -> None:
    desktop = tmp_path / "vlc.desktop"
    desktop.write_text("[Desktop Entry]\nType=Application\nName=VLC\nExec=vlc %U\n")
    commands = _Commands()

    receipt = GioAppLauncher(tmp_path, run=commands.run, systemd_run="/usr/bin/systemd-run").launch(
        "vlc"
    )

    (argv,) = commands.argvs
    assert argv[:3] == ["/usr/bin/systemd-run", "--user", "--scope"]
    assert argv[-4:] == ["--", "gio", "launch", str(desktop)]
    assert receipt.unit is not None
