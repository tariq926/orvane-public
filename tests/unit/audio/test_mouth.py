"""Mouth opening from reply PCM."""

from __future__ import annotations

import array

import pytest

from orvane_audio.mouth import MouthSpeaker, opening_from_pcm


def _pcm(*samples: float) -> bytes:
    """s16le bytes from samples in [-1, 1]."""
    data = array.array("h", (max(-32768, min(32767, int(s * 32767))) for s in samples))
    return data.tobytes()


def test_silence_keeps_the_mouth_closed() -> None:
    assert opening_from_pcm(_pcm(*([0.0] * 160)), frames=3) == 0


def test_soft_speech_opens_halfway() -> None:
    assert opening_from_pcm(_pcm(*([0.10] * 160)), frames=3) == 1


def test_loud_speech_opens_fully() -> None:
    assert opening_from_pcm(_pcm(*([0.5] * 160)), frames=3) == 2


def test_opening_never_exceeds_frame_count() -> None:
    assert opening_from_pcm(_pcm(*([0.9] * 160)), frames=2) == 1
    assert opening_from_pcm(_pcm(*([0.9] * 160)), frames=1) == 0


def test_odd_length_pcm_is_treated_as_closed() -> None:
    assert opening_from_pcm(b"\x00\x01\x00", frames=3) == 0


@pytest.mark.asyncio
async def test_mouth_speaker_forwards_playback_and_closes_on_cancel() -> None:
    openings: list[int] = []
    played: list[bytes] = []

    class Inner:
        playing = False

        def play(self, pcm: bytes) -> None:
            played.append(pcm)
            self.playing = True

        def cancel(self) -> None:
            self.playing = False

        async def drained(self) -> None:
            self.playing = False

    loud = _pcm(*([0.6] * 320))  # one 20 ms window at 16 kHz
    speaker = MouthSpeaker(Inner(), frames=3, on_opening=openings.append)
    speaker.play(loud)
    # Timers fire on the running loop; give them a tick.
    await __import__("asyncio").sleep(0.05)
    speaker.cancel()
    await speaker.drained()

    assert played == [loud]
    assert 2 in openings
    assert openings[-1] == 0
