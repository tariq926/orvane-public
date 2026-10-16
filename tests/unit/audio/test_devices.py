"""Microphone and speaker adapters, driven by fake PortAudio streams from another thread."""

from __future__ import annotations

import asyncio
import sys
import threading
import types
from collections.abc import Callable
from typing import Any

import pytest

from orvane_audio import devices
from orvane_audio.devices import (
    CAPTURE_QUEUE_FRAMES,
    SoundDeviceMicrophone,
    SoundDevicePlayer,
    open_input_stream,
    open_output_stream,
)
from orvane_audio.errors import AudioDeviceError
from orvane_audio.vad import FRAME_BYTES, FRAME_SAMPLES

WAIT_S = 2.0


class _FakeStream:
    def __init__(self, device: str | None, callback: Callable[..., None]) -> None:
        self.device = device
        self.callback = callback
        self.stopped = False
        self.closed = False

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


class _Opener:
    def __init__(self) -> None:
        self.stream: _FakeStream | None = None

    def __call__(self, device: str | None, callback: Callable[..., None]) -> _FakeStream:
        self.stream = _FakeStream(device, callback)
        return self.stream

    def call_from_portaudio(self, *args: Any) -> None:
        """Invoke the callback on another thread, as PortAudio does."""
        assert self.stream is not None
        thread = threading.Thread(target=self.stream.callback, args=args)
        thread.start()
        thread.join()


def _numbered(index: int) -> bytes:
    return bytes([index % 256]) * FRAME_BYTES


async def _next_frames(microphone: SoundDeviceMicrophone, count: int) -> list[bytes]:
    frames: list[bytes] = []
    async with asyncio.timeout(WAIT_S):
        async for item in microphone.frames():
            frames.append(item)
            if len(frames) == count:
                break
    return frames


async def test_the_microphone_opens_on_entry_and_releases_on_exit() -> None:
    opener = _Opener()

    async with SoundDeviceMicrophone(device="pulse", open_stream=opener):
        assert opener.stream is not None
        assert opener.stream.device == "pulse"
        assert not opener.stream.closed

    assert opener.stream.stopped
    assert opener.stream.closed


async def test_captured_blocks_of_any_size_are_cut_into_whole_frames() -> None:
    opener = _Opener()
    audio = _numbered(1) + _numbered(2) + _numbered(3)

    async with SoundDeviceMicrophone(open_stream=opener) as microphone:
        opener.call_from_portaudio(memoryview(audio[:700]), 350, None, None)
        opener.call_from_portaudio(memoryview(audio[700:2000]), 650, None, None)
        opener.call_from_portaudio(memoryview(audio[2000:]), 536, None, None)

        frames = await _next_frames(microphone, 3)

    assert frames == [_numbered(1), _numbered(2), _numbered(3)]


async def test_when_the_loop_falls_behind_the_oldest_frames_are_dropped() -> None:
    opener = _Opener()
    extra = 3

    async with SoundDeviceMicrophone(open_stream=opener) as microphone:
        for index in range(CAPTURE_QUEUE_FRAMES + extra):
            opener.call_from_portaudio(memoryview(_numbered(index)), FRAME_SAMPLES, None, None)
        await asyncio.sleep(0.05)

        frames = await _next_frames(microphone, CAPTURE_QUEUE_FRAMES)

    assert frames[0] == _numbered(extra)
    assert frames[-1] == _numbered(CAPTURE_QUEUE_FRAMES + extra - 1)


async def test_a_microphone_that_stops_delivering_is_a_device_failure() -> None:
    async with SoundDeviceMicrophone(open_stream=_Opener(), stall_s=0.05) as microphone:
        with pytest.raises(AudioDeviceError, match="stopped"):
            await _next_frames(microphone, 1)


async def test_the_speaker_plays_silence_until_given_audio() -> None:
    opener = _Opener()
    buffer = bytearray(b"\xff" * FRAME_BYTES)

    async with SoundDevicePlayer(open_stream=opener) as speaker:
        opener.call_from_portaudio(memoryview(buffer), FRAME_SAMPLES, None, None)

        assert not speaker.playing
    assert buffer == bytes(FRAME_BYTES)


async def test_queued_audio_is_played_in_order_then_padded_with_silence() -> None:
    opener = _Opener()
    first, second = bytearray(FRAME_BYTES), bytearray(FRAME_BYTES)

    async with SoundDevicePlayer(open_stream=opener) as speaker:
        speaker.play(b"\x01" * 600)
        speaker.play(b"\x02" * 600)
        opener.call_from_portaudio(memoryview(first), FRAME_SAMPLES, None, None)
        assert speaker.playing
        opener.call_from_portaudio(memoryview(second), FRAME_SAMPLES, None, None)

        async with asyncio.timeout(WAIT_S):
            await speaker.drained()
        assert not speaker.playing

    assert first == b"\x01" * 600 + b"\x02" * (FRAME_BYTES - 600)
    assert second == b"\x02" * (1200 - FRAME_BYTES) + bytes(2 * FRAME_BYTES - 1200)


async def test_audio_queued_while_the_buffer_empties_keeps_the_speaker_busy() -> None:
    opener = _Opener()

    async with SoundDevicePlayer(open_stream=opener) as speaker:
        speaker.play(b"\x01" * FRAME_BYTES)
        opener.call_from_portaudio(memoryview(bytearray(FRAME_BYTES)), FRAME_SAMPLES, None, None)
        speaker.play(b"\x02" * 2)
        await asyncio.sleep(0.05)

        assert speaker.playing
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await speaker.drained()


async def test_cancel_drops_everything_queued_at_once() -> None:
    opener = _Opener()
    buffer = bytearray(FRAME_BYTES)

    async with SoundDevicePlayer(open_stream=opener) as speaker:
        speaker.play(b"\x01" * 5000)
        speaker.cancel()

        async with asyncio.timeout(WAIT_S):
            await speaker.drained()
        opener.call_from_portaudio(memoryview(buffer), FRAME_SAMPLES, None, None)

    assert buffer == bytes(FRAME_BYTES)


async def test_audio_beyond_the_queue_limit_is_dropped(caplog: pytest.LogCaptureFixture) -> None:
    opener = _Opener()
    buffer = bytearray(FRAME_BYTES)

    async with SoundDevicePlayer(open_stream=opener, max_queued_bytes=100) as speaker:
        speaker.play(b"\x01" * 80)
        speaker.play(b"\x02" * 40)
        opener.call_from_portaudio(memoryview(buffer), FRAME_SAMPLES, None, None)

    assert buffer == b"\x01" * 80 + bytes(FRAME_BYTES - 80)
    assert "audio.playback_dropped" in caplog.text


async def test_leaving_the_speaker_silences_it_and_releases_the_device() -> None:
    opener = _Opener()

    async with SoundDevicePlayer(open_stream=opener) as speaker:
        speaker.play(b"\x01" * 100)

    assert not speaker.playing
    assert opener.stream is not None
    assert opener.stream.stopped
    assert opener.stream.closed


class _PortAudioError(Exception):
    pass


def _fake_sounddevice(*, construct_fails: bool = False, start_fails: bool = False) -> Any:
    module = types.ModuleType("sounddevice")
    made: list[Any] = []

    class Stream:
        def __init__(self, **settings: Any) -> None:
            if construct_fails:
                raise _PortAudioError
            self.settings = settings
            self.closed = False
            made.append(self)

        def start(self) -> None:
            if start_fails:
                raise _PortAudioError

        def close(self) -> None:
            self.closed = True

    for name, value in {
        "PortAudioError": _PortAudioError,
        "RawInputStream": Stream,
        "RawOutputStream": Stream,
        "made": made,
    }.items():
        setattr(module, name, value)
    return module


@pytest.mark.parametrize("opener", [open_input_stream, open_output_stream])
def test_streams_are_opened_mono_16_bit_at_16_khz_one_frame_per_block(
    monkeypatch: pytest.MonkeyPatch, opener: Callable[..., Any]
) -> None:
    fake = _fake_sounddevice()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)

    opener("pulse", print)

    [stream] = fake.made
    settings = stream.settings
    assert settings["samplerate"] == 16_000
    assert settings["channels"] == 1
    assert settings["dtype"] == "int16"
    assert settings["blocksize"] == FRAME_SAMPLES
    assert settings["device"] == "pulse"


@pytest.mark.parametrize(
    ("fake", "message"),
    [
        (_fake_sounddevice(construct_fails=True), "could not be opened"),
        (_fake_sounddevice(start_fails=True), "could not be started"),
    ],
)
def test_a_device_that_cannot_open_or_start_is_a_device_error(
    monkeypatch: pytest.MonkeyPatch, fake: Any, message: str
) -> None:
    monkeypatch.setitem(sys.modules, "sounddevice", fake)

    with pytest.raises(AudioDeviceError, match=message):
        open_input_stream(None, print)
    assert all(stream.closed for stream in fake.made)


def test_a_missing_portaudio_library_is_a_device_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "sounddevice":
            raise OSError("PortAudio library not found")
        return real_import(name, *args, **kwargs)

    real_import = __import__
    monkeypatch.delitem(sys.modules, "sounddevice", raising=False)
    monkeypatch.setattr("builtins.__import__", refuse)

    with pytest.raises(AudioDeviceError, match="PortAudio"):
        devices.open_output_stream(None, print)
