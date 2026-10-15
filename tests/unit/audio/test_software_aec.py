"""In-process NLMS echo canceller."""

from __future__ import annotations

import struct

from orvane_audio.software_aec import SoftwareEchoCanceller


def _pcm(*samples: int) -> bytes:
    return struct.pack("<" + "h" * len(samples), *samples)


def test_process_returns_same_length() -> None:
    aec = SoftwareEchoCanceller(taps=16, mu=0.1)
    aec.push_reference(_pcm(1000, 2000, 3000, 4000))
    out = aec.process(_pcm(1000, 2000, 3000, 4000))
    assert len(out) == 8


def test_odd_bytes_pass_through() -> None:
    aec = SoftwareEchoCanceller(taps=16)
    assert aec.process(b"\x01") == b"\x01"
