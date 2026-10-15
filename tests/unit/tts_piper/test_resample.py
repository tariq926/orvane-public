"""Resampling Piper's 22,050 Hz speech to 16 kHz keeps the speech band and drops what aliases."""

from __future__ import annotations

import numpy as np
import pytest
from numpy.typing import NDArray
from orvane_tts_piper.resample import resample

_PIPER_RATE = 22_050
_WIRE_RATE = 16_000


def _tone(frequency: float, *, rate: int = _PIPER_RATE, seconds: float = 1.0) -> NDArray[np.int16]:
    t = np.arange(int(rate * seconds)) / rate
    return np.round(0.5 * 32767 * np.sin(2 * np.pi * frequency * t)).astype(np.int16)


def _rms(samples: NDArray[np.int16]) -> float:
    middle = samples[len(samples) // 4 : -len(samples) // 4].astype(np.float64)
    return float(np.sqrt(np.mean(middle**2)))


def _peak_hz(samples: NDArray[np.int16], rate: int) -> float:
    spectrum = np.abs(np.fft.rfft(samples.astype(np.float64)))
    return float(np.fft.rfftfreq(len(samples), 1 / rate)[np.argmax(spectrum)])


def test_the_length_scales_with_the_rate() -> None:
    assert len(resample(_tone(440), _PIPER_RATE, _WIRE_RATE)) == _WIRE_RATE
    assert len(resample(np.zeros(441, dtype=np.int16), 44_100, 16_000)) == 160


def test_a_speech_band_tone_keeps_its_pitch_and_loudness() -> None:
    original = _tone(440)

    resampled = resample(original, _PIPER_RATE, _WIRE_RATE)

    assert _peak_hz(resampled, _WIRE_RATE) == pytest.approx(440, abs=2)
    assert _rms(resampled) == pytest.approx(_rms(original), rel=0.02)


def test_a_tone_above_the_new_nyquist_is_removed_not_folded() -> None:
    above = _tone(10_000)

    resampled = resample(above, _PIPER_RATE, _WIRE_RATE)

    assert _rms(resampled) < _rms(above) / 100


def test_upsampling_keeps_the_tone() -> None:
    resampled = resample(_tone(440, rate=_WIRE_RATE), _WIRE_RATE, 48_000)

    assert _peak_hz(resampled, 48_000) == pytest.approx(440, abs=2)


def test_full_scale_ringing_is_clipped_not_wrapped() -> None:
    square = np.tile(np.array([32767] * 20 + [-32768] * 20, dtype=np.int16), 200)

    resampled = resample(square, _PIPER_RATE, _WIRE_RATE)

    assert resampled.dtype == np.int16
    assert resampled.max() == 32767
    assert resampled.min() == -32768
    assert np.all(np.abs(np.diff(resampled.astype(np.int32))) < 65535)


def test_the_same_rate_returns_an_equal_copy() -> None:
    original = _tone(440)

    same = resample(original, _PIPER_RATE, _PIPER_RATE)

    assert np.array_equal(same, original)
    assert same is not original


def test_silence_and_emptiness_pass_through() -> None:
    assert not resample(np.zeros(2205, dtype=np.int16), _PIPER_RATE, _WIRE_RATE).any()
    assert len(resample(np.zeros(0, dtype=np.int16), _PIPER_RATE, _WIRE_RATE)) == 0


@pytest.mark.parametrize(("source", "target"), [(0, 16_000), (22_050, 0), (-1, 16_000)])
def test_rates_must_be_positive(source: int, target: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        resample(np.zeros(4, dtype=np.int16), source, target)
