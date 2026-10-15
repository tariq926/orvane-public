# SPDX-License-Identifier: GPL-3.0-or-later
"""Band-limited resampling of 16-bit mono speech to the wire's 16 kHz.

Piper voices produce 22,050 Hz audio. Each output sample is a windowed-sinc interpolation of the
input around its position, with the cut-off below the lower of the two Nyquist frequencies, so
downsampling does not fold high frequencies back into the speech band.
"""

from __future__ import annotations

from typing import Final

import numpy as np
from numpy.typing import NDArray

HALF_TAPS: Final = 16
"""Input samples used on each side of an output position."""
ROLLOFF: Final = 0.94
"""Cut-off as a fraction of the lower Nyquist frequency, leaving room for the filter's skirt."""
_BLOCK: Final = 8192
_FULL_SCALE: Final = 32768.0


def resample(samples: NDArray[np.int16], source_rate: int, target_rate: int) -> NDArray[np.int16]:
    """Return `samples` at `target_rate`; `len` scales by `target_rate / source_rate`, rounded down.

    Raises:
        ValueError: A rate is not positive.
    """
    if source_rate <= 0 or target_rate <= 0:
        raise ValueError("sample rates must be positive")
    if source_rate == target_rate:
        return samples.copy()
    signal = samples.astype(np.float64) / _FULL_SCALE
    ratio = target_rate / source_rate
    cutoff = 0.5 * min(1.0, ratio) * ROLLOFF
    count = len(signal) * target_rate // source_rate
    output = np.empty(count, dtype=np.float64)
    offsets = np.arange(-HALF_TAPS + 1, HALF_TAPS + 1)
    for start in range(0, count, _BLOCK):
        positions = np.arange(start, min(start + _BLOCK, count)) / ratio
        indices = np.floor(positions).astype(np.int64)[:, None] + offsets[None, :]
        distance = positions[:, None] - indices
        kernel = 2.0 * cutoff * np.sinc(2.0 * cutoff * distance) * _blackman(distance / HALF_TAPS)
        inside = (indices >= 0) & (indices < len(signal))
        taken = signal[np.clip(indices, 0, max(len(signal) - 1, 0))] * inside
        output[start : start + len(positions)] = np.sum(taken * kernel, axis=1)
    scaled = np.round(output * _FULL_SCALE)
    return np.clip(scaled, -_FULL_SCALE, _FULL_SCALE - 1).astype(np.int16)


def _blackman(u: NDArray[np.float64]) -> NDArray[np.float64]:
    """The Blackman window over `u` in [-1, 1], zero outside."""
    window = 0.42 + 0.5 * np.cos(np.pi * u) + 0.08 * np.cos(2.0 * np.pi * u)
    return np.where(np.abs(u) <= 1.0, window, 0.0)
