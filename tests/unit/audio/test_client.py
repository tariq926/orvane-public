"""The audio client over a real socket pair: turns, replies, barge-in, cancel and failures."""

from __future__ import annotations

import asyncio
import socket
import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import pytest
from fakes.audio import (
    FakeDetector,
    FakeDisplay,
    FakeMicrophone,
    FakeSpeaker,
    frame,
    split_frames,
    tag_of,
)

from orvane.voice.errors import ConnectionClosedError, ProtocolError
from orvane.voice.protocol import (
    AudioChunk,
    AudioEvent,
    BargeIn,
    CancelSpeech,
    DaemonCommand,
    PlaybackFinished,
    ReplyEnded,
    ReplyText,
    SpeechEnded,
    SpeechStarted,
    StopHeard,
    TranscriptFinal,
    TranscriptPartial,
    decode_from_audio,
    encode_frame,
)
from orvane.voice.transport import close_connection, read_frame, write_frame
from orvane_audio.client import AudioClient, AudioDevices
from orvane_audio.endpoint import EndpointConfig
from orvane_audio.errors import AudioDeviceError
from orvane_audio.shortcuts import MicMode, QueueShortcuts, ShortcutEvent, ShortcutKind
from orvane_audio.vad import FRAME_US

CONFIG = EndpointConfig(
    start_frames=2, end_frames=2, barge_in_frames=3, preroll_frames=4, max_turn_frames=50
)
SPEECH = 0.9
QUIET = 0.05
BETWEEN = 0.6
"""Starts a turn normally, but is below the barge-in threshold."""
WAIT_S = 2.0
REPLY = b"\x01\x00" * 160


@dataclass
class Daemon:
    """The daemon's end of the socket."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter

    async def receive(self) -> AudioEvent | AudioChunk:
        async with asyncio.timeout(WAIT_S):
            header, body = await read_frame(self.reader)
        return decode_from_audio(header, body)

    async def receive_turn_audio(self, count: int) -> list[int]:
        """Read `count` frames of audio and return their tags."""
        tags: list[int] = []
        while len(tags) < count:
            chunk = await self.receive()
            assert isinstance(chunk, AudioChunk), chunk
            tags += [tag_of(pcm) for pcm in split_frames(chunk.pcm)]
        assert len(tags) == count
        return tags

    async def send(self, message: DaemonCommand | AudioChunk) -> None:
        await write_frame(self.writer, encode_frame(message))

    async def nothing_more(self) -> None:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.2):
                await read_frame(self.reader)


@dataclass
class Rig:
    microphone: FakeMicrophone
    speaker: FakeSpeaker
    detector: FakeDetector
    display: FakeDisplay
    client: AudioClient
    writers: list[asyncio.StreamWriter] = field(default_factory=list)

    async def connect(self) -> tuple[Daemon, asyncio.Task[None]]:
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        reader, writer = await asyncio.open_unix_connection(sock=ours)
        daemon_reader, daemon_writer = await asyncio.open_unix_connection(sock=theirs)
        self.writers += [writer, daemon_writer]
        devices = AudioDevices(self.microphone, self.speaker)
        serving = asyncio.create_task(self.client.serve(reader, writer, devices))
        return Daemon(daemon_reader, daemon_writer), serving

    async def aclose(self) -> None:
        for writer in self.writers:
            await close_connection(writer)

    async def settled(self) -> None:
        """Wait until every fed frame has been scored."""
        for _ in range(200):
            if self.microphone.drained:
                await asyncio.sleep(0.01)
                return
            await asyncio.sleep(0.005)
        raise AssertionError("the client stopped consuming frames")


def _rig(detector: FakeDetector) -> Rig:
    microphone, speaker, display = FakeMicrophone(), FakeSpeaker(), FakeDisplay()
    client = AudioClient(detector, config=CONFIG, display=display, mode=MicMode.OPEN)
    return Rig(microphone, speaker, detector, display, client)


@pytest.fixture
async def rig() -> AsyncIterator[Rig]:
    opened = _rig(FakeDetector())
    yield opened
    await opened.aclose()


@pytest.fixture
async def connected(rig: Rig) -> AsyncIterator[tuple[Rig, Daemon, asyncio.Task[None]]]:
    daemon, serving = await rig.connect()
    yield rig, daemon, serving
    serving.cancel()
    await asyncio.wait({serving})


async def _speak_a_turn(rig: Rig, daemon: Daemon, *, turn: int, first_tag: int = 0) -> None:
    """Speak and pause, consuming the start, the audio and the end."""
    rig.microphone.feed(
        frame(SPEECH, tag=first_tag),
        frame(SPEECH, tag=first_tag + 1),
        frame(QUIET, tag=first_tag + 2),
        frame(QUIET, tag=first_tag + 3),
    )
    started = await daemon.receive()
    assert started in (SpeechStarted(turn=turn), BargeIn(turn=turn))
    await daemon.receive_turn_audio(4)
    assert await daemon.receive() == SpeechEnded(turn=turn, endpoint_us=2 * FRAME_US)


async def test_a_turn_is_announced_then_sent_with_its_pre_roll_then_ended(connected) -> None:
    rig, daemon, _ = connected
    quiet = [frame(QUIET, tag=tag) for tag in range(1, 7)]
    rig.microphone.feed(
        *quiet,
        frame(SPEECH, tag=7),
        frame(SPEECH, tag=8),
        frame(SPEECH, tag=9),
        frame(QUIET, tag=10),
        frame(QUIET, tag=11),
    )

    assert await daemon.receive() == SpeechStarted(turn=1)
    assert await daemon.receive_turn_audio(4) == [5, 6, 7, 8]
    assert await daemon.receive_turn_audio(3) == [9, 10, 11]
    assert await daemon.receive() == SpeechEnded(turn=1, endpoint_us=2 * FRAME_US)


async def test_audio_outside_a_turn_is_never_sent(connected) -> None:
    rig, daemon, _ = connected

    rig.microphone.feed(*[frame(QUIET)] * 20, frame(SPEECH), frame(QUIET), frame(BETWEEN - 0.3))
    await rig.settled()

    await daemon.nothing_more()
    assert rig.detector.scored == 23


async def test_a_reply_is_played_and_reported_once_heard(connected) -> None:
    rig, daemon, _ = connected
    await _speak_a_turn(rig, daemon, turn=1)

    await daemon.send(AudioChunk(turn=1, pcm=REPLY))
    await daemon.send(ReplyEnded(turn=1))
    await daemon.nothing_more()
    rig.speaker.finish()

    assert await daemon.receive() == PlaybackFinished(turn=1)
    assert rig.speaker.played == [REPLY]


async def test_a_silent_reply_is_reported_at_once(connected) -> None:
    rig, daemon, _ = connected
    await _speak_a_turn(rig, daemon, turn=1)

    await daemon.send(ReplyEnded(turn=1))

    assert await daemon.receive() == PlaybackFinished(turn=1)


async def test_audio_for_a_turn_with_no_reply_owed_is_dropped(connected) -> None:
    rig, daemon, _ = connected

    await daemon.send(AudioChunk(turn=7, pcm=REPLY))
    await daemon.send(ReplyEnded(turn=7))
    await _speak_a_turn(rig, daemon, turn=1)
    await daemon.send(AudioChunk(turn=2, pcm=REPLY))

    await daemon.nothing_more()
    assert rig.speaker.played == []


async def test_speaking_over_a_reply_cuts_it_and_barges_in(connected) -> None:
    rig, daemon, _ = connected
    await _speak_a_turn(rig, daemon, turn=1)
    await daemon.send(AudioChunk(turn=1, pcm=REPLY))
    await asyncio.sleep(0.05)
    cancels = rig.speaker.cancels

    rig.microphone.feed(*[frame(SPEECH)] * 3)

    assert await daemon.receive() == BargeIn(turn=2)
    assert rig.speaker.cancels == cancels + 1
    await daemon.send(AudioChunk(turn=1, pcm=REPLY))
    await daemon.send(ReplyEnded(turn=1))
    await daemon.receive_turn_audio(3)
    await daemon.nothing_more()
    assert rig.speaker.played == [REPLY]


async def test_over_a_playing_reply_ordinary_speech_does_not_interrupt(connected) -> None:
    rig, daemon, _ = connected
    await _speak_a_turn(rig, daemon, turn=1)
    await daemon.send(AudioChunk(turn=1, pcm=REPLY))
    await asyncio.sleep(0.05)

    rig.microphone.feed(*[frame(BETWEEN)] * 10)
    await rig.settled()

    await daemon.nothing_more()
    assert rig.speaker.playing


async def test_speaking_while_the_reply_is_being_prepared_barges_in(connected) -> None:
    rig, daemon, _ = connected
    await _speak_a_turn(rig, daemon, turn=1)

    rig.microphone.feed(frame(BETWEEN), frame(BETWEEN))

    assert await daemon.receive() == BargeIn(turn=2)


async def test_a_reply_cut_while_draining_is_not_reported(connected) -> None:
    rig, daemon, _ = connected
    await _speak_a_turn(rig, daemon, turn=1)
    await daemon.send(AudioChunk(turn=1, pcm=REPLY))
    await daemon.send(ReplyEnded(turn=1))
    await asyncio.sleep(0.05)

    rig.microphone.feed(*[frame(SPEECH)] * 3)

    assert await daemon.receive() == BargeIn(turn=2)
    await daemon.receive_turn_audio(3)
    await daemon.nothing_more()


async def test_cancel_speech_cuts_the_reply_and_the_next_turn_is_a_fresh_start(connected) -> None:
    rig, daemon, _ = connected
    await _speak_a_turn(rig, daemon, turn=1)
    await daemon.send(AudioChunk(turn=1, pcm=REPLY))
    await asyncio.sleep(0.05)
    cancels = rig.speaker.cancels

    await daemon.send(CancelSpeech(turn=1))
    await asyncio.sleep(0.05)

    assert rig.speaker.cancels == cancels + 1
    assert not rig.speaker.playing
    rig.microphone.feed(frame(SPEECH), frame(SPEECH))
    assert await daemon.receive() == SpeechStarted(turn=2)


async def test_cancel_speech_for_another_turn_is_ignored(connected) -> None:
    rig, daemon, _ = connected
    await _speak_a_turn(rig, daemon, turn=1)
    await daemon.send(AudioChunk(turn=1, pcm=REPLY))
    await asyncio.sleep(0.05)

    await daemon.send(CancelSpeech(turn=0))
    await asyncio.sleep(0.05)

    assert rig.speaker.playing


async def _shown(rig: Rig, expected: list[tuple[str, str]]) -> None:
    """Wait until the display shows `expected`; the bound keeps a broken test finite."""
    for _ in range(200):
        if rig.display.shown == expected:
            return
        await asyncio.sleep(0.005)
    assert rig.display.shown == expected


async def test_the_live_transcript_is_shown_while_the_user_speaks(connected) -> None:
    rig, daemon, _ = connected
    rig.microphone.feed(frame(SPEECH), frame(SPEECH))
    assert await daemon.receive() == SpeechStarted(turn=1)

    await daemon.send(TranscriptPartial(turn=1, text="make a"))
    await daemon.send(TranscriptPartial(turn=1, text="make a folder"))

    await _shown(rig, [("partial", "make a"), ("partial", "make a folder")])


async def test_the_transcript_and_reply_are_shown_after_the_turn(connected) -> None:
    rig, daemon, _ = connected
    await _speak_a_turn(rig, daemon, turn=1)

    await daemon.send(TranscriptPartial(turn=1, text="make a fol"))
    await daemon.send(TranscriptFinal(turn=1, text="make a folder"))
    await daemon.send(ReplyText(turn=1, text="Done."))
    await daemon.send(AudioChunk(turn=1, pcm=REPLY))
    await daemon.send(ReplyText(turn=1, text="It is called notes."))

    await _shown(
        rig,
        [
            ("partial", "make a fol"),
            ("final", "make a folder"),
            ("reply", "Done."),
            ("reply", "It is called notes."),
        ],
    )


async def test_text_about_other_turns_is_not_shown(connected) -> None:
    rig, daemon, _ = connected
    await _speak_a_turn(rig, daemon, turn=1)

    for stale in (
        TranscriptPartial(turn=2, text="partial for no turn"),
        TranscriptFinal(turn=2, text="final for no turn"),
        ReplyText(turn=0, text="reply for an old turn"),
    ):
        await daemon.send(stale)
    await daemon.send(TranscriptFinal(turn=1, text="current"))

    await _shown(rig, [("final", "current")])


async def test_the_daemon_closing_ends_serve_and_silences_the_speaker(connected) -> None:
    rig, daemon, serving = connected
    await _speak_a_turn(rig, daemon, turn=1)
    await daemon.send(AudioChunk(turn=1, pcm=REPLY))
    await asyncio.sleep(0.05)

    daemon.writer.close()

    with pytest.raises(ConnectionClosedError):
        await asyncio.wait_for(serving, WAIT_S)
    assert not rig.speaker.playing


async def test_a_malformed_daemon_frame_ends_serve(connected) -> None:
    _, daemon, serving = connected

    daemon.writer.write(b"\x00\x00\x00\x02\x09\x00")
    await daemon.writer.drain()

    with pytest.raises(ProtocolError):
        await asyncio.wait_for(serving, WAIT_S)


async def test_a_microphone_failure_ends_serve(connected) -> None:
    rig, _, serving = connected

    rig.microphone.fail()

    with pytest.raises(AudioDeviceError):
        await asyncio.wait_for(serving, WAIT_S)


async def test_turn_numbers_keep_rising_across_connections(rig: Rig) -> None:
    daemon, serving = await rig.connect()
    await _speak_a_turn(rig, daemon, turn=1)
    daemon.writer.close()
    with pytest.raises(ConnectionClosedError):
        await asyncio.wait_for(serving, WAIT_S)
    resets = rig.detector.resets

    daemon, serving = await rig.connect()
    try:
        await _speak_a_turn(rig, daemon, turn=2)
    finally:
        serving.cancel()
        await asyncio.wait({serving})

    assert rig.detector.resets > resets


async def test_a_turn_cut_by_disconnect_does_not_leak_into_the_next_connection(rig: Rig) -> None:
    daemon, serving = await rig.connect()
    rig.microphone.feed(frame(SPEECH), frame(SPEECH), frame(SPEECH))
    assert await daemon.receive() == SpeechStarted(turn=1)
    await daemon.receive_turn_audio(3)
    daemon.writer.close()
    with pytest.raises(ConnectionClosedError):
        await asyncio.wait_for(serving, WAIT_S)

    daemon, serving = await rig.connect()
    try:
        rig.microphone.feed(frame(QUIET), frame(QUIET), frame(SPEECH), frame(SPEECH))
        assert await daemon.receive() == SpeechStarted(turn=2)
    finally:
        serving.cancel()
        await asyncio.wait({serving})


class _BlockingDetector(FakeDetector):
    """Holds each frame's scoring until released, and records the order of calls."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls: list[str] = []

    def probability(self, pcm: bytes) -> float:
        self.entered.set()
        self.release.wait(WAIT_S)
        self.calls.append("scored")
        return super().probability(pcm)

    def reset(self) -> None:
        self.calls.append("reset")
        super().reset()


async def test_stopping_mid_detection_waits_for_the_model_before_resetting_it() -> None:
    detector = _BlockingDetector()
    rig = _rig(detector)
    _, serving = await rig.connect()
    rig.microphone.feed(frame(QUIET))
    assert await asyncio.to_thread(detector.entered.wait, WAIT_S)

    serving.cancel()
    done, _ = await asyncio.wait({serving}, timeout=0.1)
    assert not done
    detector.release.set()
    await asyncio.wait({serving}, timeout=WAIT_S)

    await rig.aclose()

    assert serving.cancelled()
    assert detector.calls[-2:] == ["scored", "reset"]


async def test_push_to_talk_starts_and_ends_a_turn() -> None:
    """With PTT, ambient speech is ignored until the talk key is pressed."""
    keys = QueueShortcuts()
    detector = FakeDetector()
    microphone, speaker, display = FakeMicrophone(), FakeSpeaker(), FakeDisplay()
    client = AudioClient(detector, config=CONFIG, display=display, mode=MicMode.PTT, shortcuts=keys)
    rig = Rig(microphone, speaker, detector, display, client)
    daemon, serving = await rig.connect()
    try:
        microphone.feed(frame(SPEECH), frame(SPEECH), frame(SPEECH))
        await rig.settled()
        await daemon.nothing_more()
        microphone.feed(*[frame(QUIET)] * CONFIG.preroll_frames)
        await rig.settled()

        keys.push(ShortcutEvent(ShortcutKind.PTT_DOWN))
        assert await daemon.receive() == SpeechStarted(turn=1)
        # Pre-roll of quiet frames is sent with the start.
        await daemon.receive_turn_audio(CONFIG.preroll_frames)
        microphone.feed(frame(SPEECH, tag=1), frame(SPEECH, tag=2))
        assert await daemon.receive_turn_audio(2) == [1, 2]

        keys.push(ShortcutEvent(ShortcutKind.PTT_UP))
        ended = await daemon.receive()
        assert isinstance(ended, SpeechEnded)
        assert ended.turn == 1
    finally:
        keys.close()
        serving.cancel()
        await asyncio.wait({serving})
        await rig.aclose()


async def test_stop_key_sends_stop_heard_and_silences_the_speaker() -> None:
    keys = QueueShortcuts()
    detector = FakeDetector()
    microphone, speaker, display = FakeMicrophone(), FakeSpeaker(), FakeDisplay()
    client = AudioClient(detector, config=CONFIG, display=display, mode=MicMode.PTT, shortcuts=keys)
    rig = Rig(microphone, speaker, detector, display, client)
    daemon, serving = await rig.connect()
    try:
        keys.push(ShortcutEvent(ShortcutKind.PTT_DOWN))
        microphone.feed(frame(SPEECH, tag=1), frame(SPEECH, tag=2))
        assert await daemon.receive() == SpeechStarted(turn=1)
        await daemon.receive_turn_audio(2)
        keys.push(ShortcutEvent(ShortcutKind.PTT_UP))
        assert isinstance(await daemon.receive(), SpeechEnded)

        await daemon.send(AudioChunk(turn=1, pcm=REPLY))
        await asyncio.sleep(0.05)
        assert speaker.played

        keys.push(ShortcutEvent(ShortcutKind.STOP))
        assert await daemon.receive() == StopHeard(turn=1)
        assert speaker.cancels >= 1
    finally:
        keys.close()
        serving.cancel()
        await asyncio.wait({serving})
        await rig.aclose()


async def test_after_a_reply_ambient_speech_can_start_the_next_turn_for_a_while() -> None:
    """The follow-up window allows VAD turns without the talk key after a reply."""
    from orvane_audio.client import FOLLOW_UP_S

    keys = QueueShortcuts()
    detector = FakeDetector()
    microphone, speaker, display = FakeMicrophone(), FakeSpeaker(), FakeDisplay()
    client = AudioClient(detector, config=CONFIG, display=display, mode=MicMode.PTT, shortcuts=keys)
    rig = Rig(microphone, speaker, detector, display, client)
    daemon, serving = await rig.connect()
    try:
        keys.push(ShortcutEvent(ShortcutKind.PTT_DOWN))
        microphone.feed(frame(SPEECH, tag=1), frame(SPEECH, tag=2))
        assert await daemon.receive() == SpeechStarted(turn=1)
        await daemon.receive_turn_audio(2)
        keys.push(ShortcutEvent(ShortcutKind.PTT_UP))
        assert isinstance(await daemon.receive(), SpeechEnded)

        await daemon.send(ReplyEnded(turn=1))
        assert await daemon.receive() == PlaybackFinished(turn=1)

        microphone.feed(
            frame(SPEECH, tag=10),
            frame(SPEECH, tag=11),
            frame(QUIET, tag=12),
            frame(QUIET, tag=13),
        )
        assert await daemon.receive() == SpeechStarted(turn=2)
        assert FOLLOW_UP_S >= 1
    finally:
        keys.close()
        serving.cancel()
        await asyncio.wait({serving})
        await rig.aclose()
