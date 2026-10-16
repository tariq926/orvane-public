"""The daemon's voice session, driven over a real socket pair with fake engines."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field

import pytest

from orvane.common.errors import OrvaneError
from orvane.voice.errors import ConnectionClosedError, ProtocolError, VoiceError
from orvane.voice.latency import Stage, StageMarker
from orvane.voice.live_transcript import PARTIAL_INTERVAL_S
from orvane.voice.ports import TurnOutcome, TurnRecord
from orvane.voice.protocol import (
    BYTES_PER_SECOND,
    MAX_PCM_BYTES,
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
    decode_from_daemon,
    encode_frame,
)
from orvane.voice.session import MAX_TURN_AUDIO_BYTES, VoiceEngines, VoiceSession
from orvane.voice.state import Transition, VoiceState
from orvane.voice.transport import read_frame, write_frame

_TIMEOUT_S = 5
_PRIVATE = "transfer the savings to account 4921"
_MIC = b"\x01\x00" * 160
_SENTENCE_PCM = b"\x02\x00" * 400
_QUARTER_SECOND = b"\x01\x00" * (BYTES_PER_SECOND // 8)
_FAST_PARTIALS = 0.005

_DisplayText = TranscriptPartial | TranscriptFinal | ReplyText
_DISPLAY_TEXT = (TranscriptPartial, TranscriptFinal, ReplyText)


class _EngineError(OrvaneError):
    """A fake engine failure."""


class _Gate:
    """Lets a test hold a fake engine mid-call and release it later."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self._released = asyncio.Event()

    async def pass_through(self) -> None:
        self.entered.set()
        await self._released.wait()

    def release(self) -> None:
        self._released.set()


@dataclass
class _Engines:
    transcript: str = "make a folder called notes"
    reply: str = "Done. I made the folder."
    speech: Callable[[str], bytes] = lambda _sentence: _SENTENCE_PCM
    stt_error: bool = False
    responder_error: bool = False
    tts_error_on: str | None = None
    record_error: bool = False
    stt_gate: _Gate | None = None
    responder_gate: _Gate | None = None
    tts_gate_on: tuple[str, _Gate] | None = None
    heard: list[bytes] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)
    responded: list[str] = field(default_factory=list)
    spoken: list[str] = field(default_factory=list)
    records: list[TurnRecord] = field(default_factory=list)
    recorded: asyncio.Event = field(default_factory=asyncio.Event)

    async def transcribe(self, pcm: bytes) -> str:
        self.heard.append(pcm)
        if self.stt_gate is not None:
            await self.stt_gate.pass_through()
        if self.stt_error:
            raise _EngineError("transcription failed")
        return self.transcript

    async def stream(self, transcript: str, marker: StageMarker):
        self.asked.append(transcript)
        marker.mark(Stage.ROUTED)
        if self.responder_gate is not None:
            await self.responder_gate.pass_through()
        if self.responder_error:
            raise _EngineError("planner failed")
        self.responded.append(transcript)
        from orvane.voice.sentences import split_sentences

        for sentence in split_sentences(self.reply):
            yield sentence

    async def synthesize(self, sentence: str) -> bytes:
        if self.tts_gate_on is not None and self.tts_gate_on[0] == sentence:
            await self.tts_gate_on[1].pass_through()
        if self.tts_error_on == sentence:
            raise _EngineError("synthesis failed")
        self.spoken.append(sentence)
        return self.speech(sentence)

    async def record(self, record: TurnRecord) -> None:
        self.records.append(record)
        self.recorded.set()
        if self.record_error:
            raise _EngineError("ledger unavailable")

    async def wait_for_records(self, count: int) -> None:
        async with asyncio.timeout(_TIMEOUT_S):
            while len(self.records) < count:
                self.recorded.clear()
                await self.recorded.wait()

    async def next_record(self) -> TurnRecord:
        await asyncio.wait_for(self.recorded.wait(), _TIMEOUT_S)
        self.recorded.clear()
        return self.records[-1]


class _Clock:
    def __init__(self) -> None:
        self.reading_ns = 0

    def monotonic_ns(self) -> int:
        self.reading_ns += 1_000_000
        return self.reading_ns


@dataclass
class _Audio:
    """The audio process's end of one connection, and the daemon task serving it."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    served: asyncio.Task[None]
    daemon_writer: asyncio.StreamWriter

    async def send(self, *messages: AudioEvent | AudioChunk) -> None:
        for message in messages:
            await write_frame(self.writer, encode_frame(message))

    texts: list[_DisplayText] = field(default_factory=list)
    """Display text received so far, which `receive` sets aside."""

    async def receive(self) -> DaemonCommand | AudioChunk:
        """Return the next audio or control message, setting display text aside in `texts`."""
        while isinstance(message := await self.receive_any(), _DISPLAY_TEXT):
            self.texts.append(message)
        return message

    async def receive_any(self) -> DaemonCommand | AudioChunk:
        frame = await asyncio.wait_for(read_frame(self.reader), _TIMEOUT_S)
        return decode_from_daemon(*frame)

    async def speak_turn(self, turn: int) -> None:
        await self.send(
            SpeechStarted(turn=turn),
            AudioChunk(turn=turn, pcm=_MIC),
            AudioChunk(turn=turn, pcm=_MIC),
            SpeechEnded(turn=turn, endpoint_us=150_000),
        )

    async def close(self) -> None:
        """Hang up, wait for the daemon to notice, and close both ends."""
        self.writer.close()
        with contextlib.suppress(VoiceError):
            await asyncio.wait_for(self.served, _TIMEOUT_S)
        for writer in (self.writer, self.daemon_writer):
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()


Connect = Callable[[], Awaitable[_Audio]]


@pytest.fixture
def engines() -> _Engines:
    return _Engines()


class _States:
    """Watches the session's transitions so a test can wait for a state without polling."""

    def __init__(self) -> None:
        self.seen: list[Transition] = []
        self._changed = asyncio.Event()

    def __call__(self, transition: Transition) -> None:
        self.seen.append(transition)
        self._changed.set()

    async def wait_for(self, condition: Callable[[], bool]) -> None:
        """Wait until `condition` holds, re-checking after every transition."""
        async with asyncio.timeout(_TIMEOUT_S):
            while not condition():
                self._changed.clear()
                await self._changed.wait()


@pytest.fixture
def states() -> _States:
    return _States()


@pytest.fixture
def partial_interval_s() -> float:
    """Overridden with `parametrize` by tests that want live transcripts quickly."""
    return PARTIAL_INTERVAL_S


@pytest.fixture
def session(engines: _Engines, states: _States, partial_interval_s: float) -> VoiceSession:
    return VoiceSession(
        VoiceEngines(stt=engines, tts=engines, responder=engines, recorder=engines),
        _Clock(),
        on_transition=states,
        partial_interval_s=partial_interval_s,
    )


@pytest.fixture
async def connect(session: VoiceSession) -> AsyncIterator[Connect]:
    """Opens connections to the session; closes all of them, then the session, afterwards."""
    opened: list[_Audio] = []

    async def open_one() -> _Audio:
        daemon_end, audio_end = socket.socketpair()
        daemon_reader, daemon_writer = await asyncio.open_connection(sock=daemon_end)
        reader, writer = await asyncio.open_connection(sock=audio_end)
        served = asyncio.create_task(session.serve(daemon_reader, daemon_writer))
        opened.append(_Audio(reader, writer, served, daemon_writer))
        return opened[-1]

    yield open_one
    for connection in opened:
        await connection.close()
    await session.aclose()


@pytest.fixture
async def audio(connect: Connect) -> _Audio:
    return await connect()


async def _receive_reply(audio: _Audio, turn: int) -> bytes:
    """Collect audio for `turn` until its `ReplyEnded`, refusing anything else."""
    pcm = b""
    while True:
        message = await audio.receive()
        if message == ReplyEnded(turn=turn):
            return pcm
        assert isinstance(message, AudioChunk)
        assert message.turn == turn
        pcm += message.pcm


# Whole turns


async def test_a_turn_is_transcribed_answered_and_spoken_sentence_by_sentence(
    session: VoiceSession, engines: _Engines, audio: _Audio, states: _States
) -> None:
    await audio.speak_turn(1)

    spoken = await _receive_reply(audio, 1)

    assert engines.heard == [_MIC + _MIC]
    assert engines.asked == ["make a folder called notes"]
    assert engines.spoken == ["Done.", "I made the folder."]
    assert spoken == _SENTENCE_PCM * 2
    assert audio.texts == [
        TranscriptFinal(turn=1, text="make a folder called notes"),
        ReplyText(turn=1, text="Done."),
        ReplyText(turn=1, text="I made the folder."),
    ]
    assert session.state is VoiceState.SPEAKING

    await audio.send(PlaybackFinished(turn=1))
    record = await engines.next_record()

    await states.wait_for(lambda: session.state is VoiceState.IDLE)
    assert [transition.after for transition in states.seen] == [
        VoiceState.LISTENING,
        VoiceState.THINKING,
        VoiceState.SPEAKING,
        VoiceState.IDLE,
    ]
    assert record.turn == 1
    assert record.outcome is TurnOutcome.SPOKEN
    assert [step.stage for step in record.waterfall.steps] == [
        Stage.TURN_ENDED,
        Stage.TRANSCRIBED,
        Stage.ROUTED,
        Stage.FIRST_AUDIO,
    ]
    assert record.waterfall.steps[0].elapsed_us == 150_000


async def test_long_speech_is_sent_in_chunks_that_fit_a_frame(
    engines: _Engines, audio: _Audio
) -> None:
    long_speech = b"\x03\x00" * (BYTES_PER_SECOND * 5 // 4)
    engines.reply = "One long sentence."
    engines.speech = lambda _sentence: long_speech
    await audio.speak_turn(1)

    chunks: list[AudioChunk] = []
    while (message := await audio.receive()) != ReplyEnded(turn=1):
        assert isinstance(message, AudioChunk)
        chunks.append(message)

    assert len(chunks) == 3
    assert all(len(chunk.pcm) <= MAX_PCM_BYTES for chunk in chunks)
    assert b"".join(chunk.pcm for chunk in chunks) == long_speech


async def test_turns_follow_one_another(engines: _Engines, audio: _Audio) -> None:
    for turn in (1, 2):
        await audio.speak_turn(turn)
        await _receive_reply(audio, turn)
        await audio.send(PlaybackFinished(turn=turn))
        assert (await engines.next_record()).turn == turn


# Silent turns


async def test_when_nothing_was_said_the_turn_ends_silently(
    session: VoiceSession, engines: _Engines, audio: _Audio
) -> None:
    engines.transcript = "   "
    await audio.speak_turn(1)

    assert await _receive_reply(audio, 1) == b""
    record = await engines.next_record()

    assert audio.texts == [TranscriptFinal(turn=1, text="")]
    assert engines.asked == []
    assert record.outcome is TurnOutcome.SILENT
    assert session.state is VoiceState.IDLE


async def test_a_turn_with_no_audio_is_not_transcribed(engines: _Engines, audio: _Audio) -> None:
    await audio.send(SpeechStarted(turn=1), SpeechEnded(turn=1, endpoint_us=0))

    assert await _receive_reply(audio, 1) == b""
    assert (await engines.next_record()).outcome is TurnOutcome.SILENT
    assert engines.heard == []


async def test_an_empty_reply_ends_the_turn_silently(
    session: VoiceSession, engines: _Engines, audio: _Audio
) -> None:
    engines.reply = ""
    await audio.speak_turn(1)

    assert await _receive_reply(audio, 1) == b""
    assert (await engines.next_record()).outcome is TurnOutcome.SILENT
    assert engines.responded == ["make a folder called notes"]
    assert session.state is VoiceState.IDLE


# Barge-in and stop


async def test_barge_in_while_thinking_drops_the_reply_and_starts_the_new_turn(
    session: VoiceSession, engines: _Engines, audio: _Audio, states: _States
) -> None:
    gate = _Gate()
    engines.responder_gate = gate
    await audio.speak_turn(1)
    await asyncio.wait_for(gate.entered.wait(), _TIMEOUT_S)

    await audio.send(BargeIn(turn=2))
    await states.wait_for(lambda: session.state is VoiceState.LISTENING)
    gate.release()
    abandoned = await engines.next_record()

    assert abandoned.turn == 1
    assert abandoned.outcome is TurnOutcome.ABANDONED
    assert engines.responded == ["make a folder called notes"]

    engines.responder_gate = None
    await audio.send(AudioChunk(turn=2, pcm=_MIC), SpeechEnded(turn=2, endpoint_us=1))
    assert await _receive_reply(audio, 2) == _SENTENCE_PCM * 2


async def test_barge_in_while_speaking_cancels_speech_and_sends_nothing_more(
    session: VoiceSession, engines: _Engines, audio: _Audio
) -> None:
    gate = _Gate()
    engines.tts_gate_on = ("I made the folder.", gate)
    await audio.speak_turn(1)
    assert await audio.receive() == AudioChunk(turn=1, pcm=_SENTENCE_PCM)
    await asyncio.wait_for(gate.entered.wait(), _TIMEOUT_S)

    await audio.send(BargeIn(turn=2))

    assert await audio.receive() == CancelSpeech(turn=1)
    gate.release()
    assert (await engines.next_record()).outcome is TurnOutcome.ABANDONED
    assert session.state is VoiceState.LISTENING
    await audio.send(SpeechEnded(turn=2, endpoint_us=1))
    assert await audio.receive() == ReplyEnded(turn=2)


async def test_stop_while_thinking_cancels_and_lets_the_action_finish_unspoken(
    session: VoiceSession, engines: _Engines, audio: _Audio
) -> None:
    gate = _Gate()
    engines.responder_gate = gate
    await audio.speak_turn(1)
    await asyncio.wait_for(gate.entered.wait(), _TIMEOUT_S)

    await audio.send(StopHeard(turn=1))

    assert await audio.receive() == CancelSpeech(turn=1)
    assert session.state is VoiceState.IDLE
    gate.release()
    assert (await engines.next_record()).outcome is TurnOutcome.ABANDONED
    assert engines.responded == ["make a folder called notes"]
    assert engines.spoken == []


async def test_stop_while_transcribing_abandons_before_the_responder_runs(
    engines: _Engines, audio: _Audio
) -> None:
    gate = _Gate()
    engines.stt_gate = gate
    await audio.speak_turn(1)
    await asyncio.wait_for(gate.entered.wait(), _TIMEOUT_S)

    await audio.send(StopHeard(turn=1))
    assert await audio.receive() == CancelSpeech(turn=1)
    gate.release()

    assert (await engines.next_record()).outcome is TurnOutcome.ABANDONED
    assert engines.asked == []


async def test_stop_before_any_turn_has_nothing_to_cancel(
    session: VoiceSession, audio: _Audio
) -> None:
    await audio.send(StopHeard(turn=0))
    await audio.speak_turn(1)

    assert await _receive_reply(audio, 1) == _SENTENCE_PCM * 2


async def test_stop_while_speaking_cancels_speech(
    session: VoiceSession, engines: _Engines, audio: _Audio
) -> None:
    await audio.speak_turn(1)
    await _receive_reply(audio, 1)

    await audio.send(StopHeard(turn=1))

    assert await audio.receive() == CancelSpeech(turn=1)
    assert session.state is VoiceState.IDLE


async def test_a_failure_after_stop_counts_as_abandoned(
    session: VoiceSession, engines: _Engines, audio: _Audio
) -> None:
    gate = _Gate()
    engines.responder_gate = gate
    engines.responder_error = True
    await audio.speak_turn(1)
    await asyncio.wait_for(gate.entered.wait(), _TIMEOUT_S)
    await audio.send(StopHeard(turn=1))
    assert await audio.receive() == CancelSpeech(turn=1)

    gate.release()

    assert (await engines.next_record()).outcome is TurnOutcome.ABANDONED
    assert session.state is VoiceState.IDLE


async def test_a_newer_speech_start_during_a_reply_is_not_a_barge_in(
    session: VoiceSession, engines: _Engines, audio: _Audio, states: _States
) -> None:
    await audio.speak_turn(1)
    await _receive_reply(audio, 1)

    await audio.send(SpeechStarted(turn=2), PlaybackFinished(turn=1))
    await engines.next_record()

    await states.wait_for(lambda: session.state is VoiceState.IDLE)


# Failures


async def test_synthesis_that_returns_no_audio_leaves_the_turn_silent(
    session: VoiceSession, engines: _Engines, audio: _Audio
) -> None:
    engines.speech = lambda _sentence: b""
    await audio.speak_turn(1)

    assert await _receive_reply(audio, 1) == b""
    assert (await engines.next_record()).outcome is TurnOutcome.SILENT
    assert session.state is VoiceState.IDLE


async def test_an_audio_process_that_stops_reading_abandons_the_turn(
    engines: _Engines, audio: _Audio
) -> None:
    gate = _Gate()
    engines.responder_gate = gate
    await audio.speak_turn(1)
    await asyncio.wait_for(gate.entered.wait(), _TIMEOUT_S)

    audio.writer.get_extra_info("socket").shutdown(socket.SHUT_RD)
    gate.release()

    assert (await engines.next_record()).outcome is TurnOutcome.ABANDONED


async def test_a_transcription_failure_ends_the_turn_without_quoting_speech(
    session: VoiceSession,
    engines: _Engines,
    audio: _Audio,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engines.stt_error = True
    engines.transcript = _PRIVATE
    caplog.set_level(logging.DEBUG)
    await audio.speak_turn(1)

    assert await _receive_reply(audio, 1) == b""
    assert (await engines.next_record()).outcome is TurnOutcome.FAILED
    assert session.state is VoiceState.IDLE
    assert _PRIVATE not in caplog.text


async def test_a_responder_failure_ends_the_turn_without_quoting_the_transcript(
    session: VoiceSession,
    engines: _Engines,
    audio: _Audio,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engines.responder_error = True
    engines.transcript = _PRIVATE
    caplog.set_level(logging.DEBUG)
    await audio.speak_turn(1)

    assert await _receive_reply(audio, 1) == b""
    assert (await engines.next_record()).outcome is TurnOutcome.FAILED
    assert session.state is VoiceState.IDLE
    assert _PRIVATE not in caplog.text


async def test_a_synthesis_failure_after_speech_began_lets_playback_finish(
    session: VoiceSession, engines: _Engines, audio: _Audio, states: _States
) -> None:
    engines.tts_error_on = "I made the folder."
    await audio.speak_turn(1)

    assert await _receive_reply(audio, 1) == _SENTENCE_PCM
    assert (await engines.next_record()).outcome is TurnOutcome.FAILED
    assert session.state is VoiceState.SPEAKING
    await audio.send(PlaybackFinished(turn=1))
    await states.wait_for(lambda: session.state is VoiceState.IDLE)


async def test_synthesized_audio_that_is_not_whole_samples_fails_the_turn(
    engines: _Engines, audio: _Audio
) -> None:
    engines.speech = lambda _sentence: b"\x01"
    await audio.speak_turn(1)

    assert await _receive_reply(audio, 1) == b""
    assert (await engines.next_record()).outcome is TurnOutcome.FAILED


async def test_a_recorder_failure_does_not_disturb_the_next_turn(
    engines: _Engines, audio: _Audio
) -> None:
    engines.record_error = True
    await audio.speak_turn(1)
    await _receive_reply(audio, 1)
    await audio.send(PlaybackFinished(turn=1))
    await engines.next_record()

    await audio.speak_turn(2)

    assert await _receive_reply(audio, 2) == _SENTENCE_PCM * 2


# Stale and hostile traffic


async def test_stale_messages_from_earlier_turns_are_ignored(
    session: VoiceSession, engines: _Engines, audio: _Audio, states: _States
) -> None:
    await audio.speak_turn(5)
    await _receive_reply(audio, 5)

    await audio.send(
        SpeechStarted(turn=4),
        AudioChunk(turn=4, pcm=_MIC),
        SpeechEnded(turn=4, endpoint_us=1),
        PlaybackFinished(turn=4),
        BargeIn(turn=3),
    )
    await audio.send(PlaybackFinished(turn=5))
    await engines.next_record()

    await states.wait_for(lambda: session.state is VoiceState.IDLE)
    assert engines.heard == [_MIC + _MIC]


async def test_audio_outside_listening_is_ignored(engines: _Engines, audio: _Audio) -> None:
    await audio.send(AudioChunk(turn=1, pcm=_MIC))
    await audio.speak_turn(1)
    await _receive_reply(audio, 1)

    assert engines.heard == [_MIC + _MIC]


async def test_a_turn_longer_than_the_limit_drops_the_connection(
    session: VoiceSession, audio: _Audio
) -> None:
    await audio.send(SpeechStarted(turn=1))
    chunk = AudioChunk(turn=1, pcm=bytes(MAX_PCM_BYTES))
    for _ in range(MAX_TURN_AUDIO_BYTES // MAX_PCM_BYTES + 1):
        await audio.send(chunk)

    with pytest.raises(ProtocolError):
        await asyncio.wait_for(audio.served, _TIMEOUT_S)
    assert session.state is VoiceState.IDLE


# Connections


async def test_a_disconnect_mid_turn_abandons_it_and_a_new_connection_starts_fresh(
    session: VoiceSession, engines: _Engines, audio: _Audio, connect: Connect
) -> None:
    gate = _Gate()
    engines.responder_gate = gate
    await audio.speak_turn(1)
    await asyncio.wait_for(gate.entered.wait(), _TIMEOUT_S)

    audio.writer.close()
    with pytest.raises(ConnectionClosedError):
        await asyncio.wait_for(audio.served, _TIMEOUT_S)
    assert session.state is VoiceState.IDLE

    engines.responder_gate = None
    second = await connect()
    await second.speak_turn(1)
    gate.release()

    assert await _receive_reply(second, 1) == _SENTENCE_PCM * 2
    await engines.wait_for_records(2)
    assert sorted(record.outcome for record in engines.records) == sorted(
        [TurnOutcome.ABANDONED, TurnOutcome.SPOKEN]
    )


async def test_aclose_cancels_turns_still_running(
    session: VoiceSession, engines: _Engines, audio: _Audio
) -> None:
    gate = _Gate()
    engines.responder_gate = gate
    await audio.speak_turn(1)
    await asyncio.wait_for(gate.entered.wait(), _TIMEOUT_S)

    await asyncio.wait_for(session.aclose(), _TIMEOUT_S)

    assert engines.responded == []


# Live transcripts


@pytest.mark.parametrize("partial_interval_s", [_FAST_PARTIALS])
async def test_what_the_user_has_said_so_far_is_sent_while_they_speak(audio: _Audio) -> None:
    await audio.send(SpeechStarted(turn=1), AudioChunk(turn=1, pcm=_QUARTER_SECOND))

    assert await audio.receive_any() == TranscriptPartial(turn=1, text="make a folder called notes")


@pytest.mark.parametrize("partial_interval_s", [_FAST_PARTIALS])
async def test_a_partial_is_sent_only_when_the_text_changes(
    engines: _Engines, audio: _Audio
) -> None:
    await audio.send(SpeechStarted(turn=1), AudioChunk(turn=1, pcm=_QUARTER_SECOND))
    assert isinstance(await audio.receive_any(), TranscriptPartial)
    await audio.send(AudioChunk(turn=1, pcm=_QUARTER_SECOND))
    await _wait_until(lambda: len(engines.heard) == 2)
    engines.transcript = "make a folder called notes please"
    await audio.send(AudioChunk(turn=1, pcm=_QUARTER_SECOND))

    assert await audio.receive_any() == TranscriptPartial(
        turn=1, text="make a folder called notes please"
    )


@pytest.mark.parametrize("partial_interval_s", [_FAST_PARTIALS])
async def test_the_final_transcription_waits_for_a_partial_in_progress(
    engines: _Engines, audio: _Audio
) -> None:
    engines.stt_gate = gate = _Gate()
    await audio.send(SpeechStarted(turn=1), AudioChunk(turn=1, pcm=_QUARTER_SECOND))
    await asyncio.wait_for(gate.entered.wait(), _TIMEOUT_S)

    await audio.send(SpeechEnded(turn=1, endpoint_us=150_000))
    await asyncio.sleep(_FAST_PARTIALS * 4)
    assert len(engines.heard) == 1

    gate.release()
    await _receive_reply(audio, 1)
    assert engines.heard == [_QUARTER_SECOND, _QUARTER_SECOND]
    assert not any(isinstance(text, TranscriptPartial) for text in audio.texts)


@pytest.mark.parametrize("partial_interval_s", [_FAST_PARTIALS])
async def test_partials_stop_when_the_turn_ends(engines: _Engines, audio: _Audio) -> None:
    await audio.send(SpeechStarted(turn=1), AudioChunk(turn=1, pcm=_QUARTER_SECOND))
    assert isinstance(await audio.receive_any(), TranscriptPartial)
    await audio.send(SpeechEnded(turn=1, endpoint_us=150_000))
    await _receive_reply(audio, 1)
    heard = len(engines.heard)

    await asyncio.sleep(_FAST_PARTIALS * 4)

    assert len(engines.heard) == heard


@pytest.mark.parametrize("partial_interval_s", [_FAST_PARTIALS])
async def test_a_failed_partial_never_logs_what_was_said(
    engines: _Engines, audio: _Audio, caplog: pytest.LogCaptureFixture
) -> None:
    engines.transcript = _PRIVATE
    engines.stt_error = True
    with caplog.at_level(logging.DEBUG):
        await audio.send(SpeechStarted(turn=1), AudioChunk(turn=1, pcm=_QUARTER_SECOND))
        await _wait_until(lambda: "voice.partial_failed" in caplog.text)

    assert _PRIVATE not in caplog.text
    assert "transcription failed" not in caplog.text


async def test_reply_text_is_not_sent_for_a_cancelled_reply(
    session: VoiceSession, engines: _Engines, audio: _Audio, states: _States
) -> None:
    gate = _Gate()
    engines.tts_gate_on = ("Done.", gate)
    await audio.speak_turn(1)
    await asyncio.wait_for(gate.entered.wait(), _TIMEOUT_S)
    await audio.send(BargeIn(turn=2))
    await states.wait_for(lambda: session.state is VoiceState.LISTENING)

    gate.release()
    engines.tts_gate_on = None
    await audio.send(SpeechEnded(turn=2, endpoint_us=150_000))
    await _receive_reply(audio, 2)

    assert not any(isinstance(text, ReplyText) and text.turn == 1 for text in audio.texts)


async def _wait_until(condition: Callable[[], bool]) -> None:
    """Yield to the session until `condition` holds; the bound keeps a broken test finite."""
    for _ in range(int(_TIMEOUT_S / _FAST_PARTIALS)):
        if condition():
            return
        await asyncio.sleep(_FAST_PARTIALS)
    raise AssertionError("condition never held")


# The kill switch: the stop key asks the daemon to halt; a stop from elsewhere silences speech


async def test_the_stop_key_asks_the_daemon_to_halt_everything(engines: _Engines) -> None:
    halts: list[str] = []
    both = asyncio.Event()

    async def halt() -> None:
        halts.append("halt")
        if len(halts) == 2:
            both.set()

    session = VoiceSession(
        VoiceEngines(stt=engines, tts=engines, responder=engines, recorder=engines, halt=halt),
        _Clock(),
    )
    daemon_end, audio_end = socket.socketpair()
    daemon_reader, daemon_writer = await asyncio.open_connection(sock=daemon_end)
    reader, writer = await asyncio.open_connection(sock=audio_end)
    served = asyncio.create_task(session.serve(daemon_reader, daemon_writer))
    audio = _Audio(reader, writer, served, daemon_writer)

    await audio.send(StopHeard(turn=0))
    await audio.send(StopHeard(turn=0))
    await asyncio.wait_for(both.wait(), _TIMEOUT_S)

    await audio.close()
    await session.aclose()


async def test_a_stop_from_elsewhere_silences_the_turn(
    session: VoiceSession, engines: _Engines, audio: _Audio
) -> None:
    gate = _Gate()
    engines.responder_gate = gate
    await audio.speak_turn(1)
    await asyncio.wait_for(gate.entered.wait(), _TIMEOUT_S)

    await session.stop()

    assert await audio.receive() == CancelSpeech(turn=1)
    assert session.state is VoiceState.IDLE
    gate.release()
    assert (await engines.next_record()).outcome is TurnOutcome.ABANDONED


async def test_a_stop_from_elsewhere_with_no_audio_process_does_nothing(
    session: VoiceSession,
) -> None:
    await session.stop()

    assert session.state is VoiceState.IDLE
