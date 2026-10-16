"""The audio client against the daemon's real voice session, over the real private socket."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from fakes import FakeMonotonicClock
from fakes.audio import (
    FakeDetector,
    FakeDisplay,
    FakeMicrophone,
    FakeSpeaker,
    frame,
    split_frames,
    tag_of,
)

from orvane.voice.latency import StageMarker
from orvane.voice.ports import TurnOutcome, TurnRecord
from orvane.voice.session import VoiceEngines, VoiceSession
from orvane.voice.state import Transition, VoiceState
from orvane.voice.transport import VoiceSocketServer, close_connection, connect_to_daemon
from orvane_audio.client import AudioClient, AudioDevices
from orvane_audio.endpoint import EndpointConfig
from orvane_audio.shortcuts import MicMode

CONFIG = EndpointConfig(
    start_frames=2, end_frames=2, barge_in_frames=3, preroll_frames=4, max_turn_frames=50
)
SPEECH = 0.9
QUIET = 0.05
WAIT_S = 5.0
POLL_S = 0.01
FIRST = b"\x01\x00" * 800
SECOND = b"\x02\x00" * 800


async def _eventually(condition: Callable[[], bool]) -> None:
    for _ in range(round(WAIT_S / POLL_S)):
        if condition():
            return
        await asyncio.sleep(POLL_S)
    raise AssertionError("the condition never held")


class _Engines:
    """Transcribes to a fixed text, replies in two sentences, and records turns."""

    def __init__(self) -> None:
        self.heard: list[bytes] = []
        self.records: asyncio.Queue[TurnRecord] = asyncio.Queue()

    async def transcribe(self, pcm: bytes) -> str:
        self.heard.append(pcm)
        return "what time is it"

    async def stream(self, _transcript: str, _marker: StageMarker):
        yield "First sentence."
        yield "Second sentence."

    async def synthesize(self, sentence: str) -> bytes:
        return FIRST if sentence.startswith("First") else SECOND

    async def record(self, record: TurnRecord) -> None:
        self.records.put_nowait(record)


@dataclass
class _Rig:
    engines: _Engines
    states: list[VoiceState]
    microphone: FakeMicrophone
    speaker: FakeSpeaker
    display: FakeDisplay
    serving: asyncio.Task[None]

    async def until(self, state: VoiceState) -> None:
        await _eventually(lambda: self.states[-1:] == [state])

    async def played(self, count: int) -> list[bytes]:
        await _eventually(lambda: len(self.speaker.played) >= count)
        return self.speaker.played


@pytest.fixture
async def rig(runtime_dir: Path) -> AsyncIterator[_Rig]:
    engines = _Engines()
    states: list[VoiceState] = []

    def track(transition: Transition) -> None:
        states.append(transition.after)

    session = VoiceSession(
        VoiceEngines(stt=engines, tts=engines, responder=engines, recorder=engines),
        FakeMonotonicClock(),
        on_transition=track,
    )
    server = VoiceSocketServer(runtime_dir, session.serve)
    await server.start()
    microphone, speaker = FakeMicrophone(), FakeSpeaker()
    display = FakeDisplay()
    client = AudioClient(FakeDetector(), config=CONFIG, display=display, mode=MicMode.OPEN)
    reader, writer = await connect_to_daemon(runtime_dir)
    serving = asyncio.create_task(client.serve(reader, writer, AudioDevices(microphone, speaker)))
    try:
        yield _Rig(engines, states, microphone, speaker, display, serving)
    finally:
        serving.cancel()
        await asyncio.wait({serving})
        await close_connection(writer)
        await server.stop()


async def test_a_spoken_turn_is_heard_answered_played_and_closed(rig: _Rig) -> None:
    rig.microphone.feed(
        frame(QUIET, tag=1),
        frame(SPEECH, tag=2),
        frame(SPEECH, tag=3),
        frame(SPEECH, tag=4),
        frame(QUIET, tag=5),
        frame(QUIET, tag=6),
        frame(QUIET, tag=7),
    )

    assert await rig.played(2) == [FIRST, SECOND]
    await rig.until(VoiceState.SPEAKING)
    rig.speaker.finish()
    await rig.until(VoiceState.IDLE)

    [heard] = rig.engines.heard
    assert [tag_of(pcm) for pcm in split_frames(heard)] == [1, 2, 3, 4, 5, 6]
    assert rig.states == [
        VoiceState.LISTENING,
        VoiceState.THINKING,
        VoiceState.SPEAKING,
        VoiceState.IDLE,
    ]
    record = await asyncio.wait_for(rig.engines.records.get(), WAIT_S)
    assert record.outcome is TurnOutcome.SPOKEN
    assert rig.display.shown == [
        ("final", "what time is it"),
        ("reply", "First sentence."),
        ("reply", "Second sentence."),
    ]


async def test_talking_over_the_reply_interrupts_it_and_starts_the_next_turn(rig: _Rig) -> None:
    rig.microphone.feed(frame(SPEECH), frame(SPEECH), frame(QUIET), frame(QUIET))
    await rig.played(1)
    await rig.until(VoiceState.SPEAKING)

    rig.microphone.feed(*[frame(SPEECH, tag=9)] * 3)
    await rig.until(VoiceState.LISTENING)
    rig.microphone.feed(frame(QUIET, tag=10), frame(QUIET, tag=11))

    await _eventually(lambda: len(rig.engines.heard) == 2)
    assert [tag_of(pcm) for pcm in split_frames(rig.engines.heard[1])] == [9, 9, 9, 10, 11]
    assert rig.states[:4] == [
        VoiceState.LISTENING,
        VoiceState.THINKING,
        VoiceState.SPEAKING,
        VoiceState.LISTENING,
    ]
