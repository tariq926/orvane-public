"""In-process NLMS echo cancellation when PipeWire's module is unavailable (ADR 0014).

Uses the reply PCM as a reference and adapts a short FIR filter to subtract its echo from the
microphone. Weaker than PipeWire's WebRTC canceller, but enough for barge-in without headphones
on many laptops.
"""

from __future__ import annotations

from typing import Final, final

import numpy as np

from orvane.voice.protocol import SAMPLE_BYTES

DEFAULT_TAPS: Final = 512
DEFAULT_MU: Final = 0.05
_FULL_SCALE: Final = 32768.0


@final
class SoftwareEchoCanceller:
    """Normalized LMS adaptive filter: mic minus estimated echo from the playback reference."""

    def __init__(self, *, taps: int = DEFAULT_TAPS, mu: float = DEFAULT_MU) -> None:
        """Start with a zero filter of `taps` coefficients and step size `mu`."""
        min_taps = 8
        if taps < min_taps:
            raise ValueError("echo canceller needs at least 8 taps")
        if not 0.0 < mu < 1.0:
            raise ValueError("echo canceller step size must be between 0 and 1")
        self._taps = taps
        self._mu = mu
        self._weights = np.zeros(taps, dtype=np.float64)
        self._ref = np.zeros(taps, dtype=np.float64)

    def push_reference(self, pcm: bytes) -> None:
        """Remember speaker PCM that may leak into the microphone."""
        if not pcm or len(pcm) % SAMPLE_BYTES:
            return
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64) / _FULL_SCALE
        if samples.size >= self._taps:
            self._ref = samples[-self._taps :].copy()
            return
        self._ref = np.concatenate([self._ref[samples.size :], samples])

    def process(self, pcm: bytes) -> bytes:
        """Return `pcm` with the estimated echo removed; empty or odd input is unchanged."""
        if not pcm or len(pcm) % SAMPLE_BYTES:
            return pcm
        mic = np.frombuffer(pcm, dtype="<i2").astype(np.float64) / _FULL_SCALE
        out = np.empty_like(mic)
        for i, sample in enumerate(mic):
            estimate = float(self._weights @ self._ref)
            error = sample - estimate
            out[i] = error
            norm = float(self._ref @ self._ref) + 1e-8
            self._weights += (self._mu * error / norm) * self._ref
            self._ref = np.roll(self._ref, -1)
            self._ref[-1] = 0.0
        clipped = np.clip(out * _FULL_SCALE, -32768, 32767).astype("<i2")
        return clipped.tobytes()
