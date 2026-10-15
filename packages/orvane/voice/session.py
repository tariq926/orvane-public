"""The daemon's side of a voice conversation (blueprint sections 9.1 and 9.3, U18).

`VoiceSession.serve` reads the audio process's messages, drives `orvane.voice.state`, collects
each turn's microphone audio, and when the turn ends runs it in a task: transcribe, hand the
transcript to the `TurnResponder` (the same path typed text takes), then synthesize and send the
reply sentence by sentence. Every turn that reached the end of speech leaves a `TurnRecord`.

Barge-in, "stop" and disconnects *abandon* a turn rather than cancel its task. Anything already
under way finishes and is recorded, so the Ledger never misses an action that happened, and undo
still works; the session simply sends nothing more for that turn. Each turn holds a ticket, and
only the current ticket may speak, so a turn from an earlier connection can never talk into a
later one even if the audio process restarts its turn numbering.

Opening and closing the microphone are the audio process's own effects; it runs the same state
machine and needs no command for them.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, final

from orvane.common.clock import MonotonicClock
from orvane.common.errors import OrvaneError
from orvane.common.log import get_logger
from orvane.voice.errors import ConnectionClosedError, ProtocolError
from orvane.voice.latency import Stage, TurnTimer
from orvane.voice.ports import (
    SpeechToText,
    TextToSpeech,
    TurnOutcome,
    TurnRecord,
    TurnRecorder,
    TurnResponder,
)
from orvane.voice.protocol import (
    BYTES_PER_SECOND,
    MAX_PCM_BYTES,
    AudioChunk,
    AudioEvent,
    BargeIn,
    CancelSpeech,
    ReplyEnded,
    SpeechEnded,
    SpeechStarted,
    StopHeard,
    decode_from_audio,
    encode_frame,
)
from orvane.voice.sentences import split_sentences
from orvane.voice.state import Effect, Transition, VoiceInput, VoiceState, step
from orvane.voice.transport import read_frame, write_frame

MAX_TURN_AUDIO_BYTES: Final = 60 * BYTES_PER_SECOND
"""A minute of speech; longer input is dictation, a separate feature, not a conversation turn."""

_NO_TURN: Final = -1

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class VoiceEngines:
    """Everything the session delegates to."""

    stt: SpeechToText
    tts: TextToSpeech
    responder: TurnResponder
    recorder: TurnRecorder


@final
class _Ticket:
    """Identifies one submitted turn; the session lets only the current ticket speak."""

    __slots__ = ("turn",)

    def __init__(self, turn: int) -> None:
        self.turn = turn


@final
class VoiceSession:
    """Serves one audio process at a time; create one per daemon."""

    def __init__(
        self,
        engines: VoiceEngines,
        clock: MonotonicClock,
        *,
        on_transition: Callable[[Transition], None] | None = None,
    ) -> None:
        """Start idle.

        Args:
            engines: Transcription, synthesis, the responder and the turn recorder.
            clock: Times each turn's stages.
            on_transition: Called after every accepted state change, for example to show the
                state in the HUD. It runs on the event loop and must return quickly.
        """
        self._engines = engines
        self._clock = clock
        self._on_transition = on_transition
        self._state = VoiceState.IDLE
        self._turn = _NO_TURN
        self._audio = bytearray()
        self._endpoint_us = 0
        self._live: _Ticket | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def state(self) -> VoiceState:
        """Where the conversation is."""
        return self._state

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Handle one audio process until it disconnects; a `ConnectionHandler`.

        Args:
            reader: Frames from the audio process.
            writer: Frames to the audio process.

        Raises:
            ConnectionClosedError: The audio process disconnected.
            ProtocolError: It sent something invalid, or a turn longer than the limit.
        """
        try:
            while True:
                message = decode_from_audio(*await read_frame(reader))
                await self._receive(message, writer)
        finally:
            self._forget_conversation()

    async def aclose(self) -> None:
        """Cancel turns still running; for daemon shutdown only, where losing them is accepted."""
        tasks = set(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks)

    async def _receive(
        self, message: AudioEvent | AudioChunk, writer: asyncio.StreamWriter
    ) -> None:
        if isinstance(message, AudioChunk):
            self._collect(message)
        elif isinstance(message, StopHeard):
            await self._apply(VoiceInput.STOP, writer)
        elif isinstance(message, SpeechStarted | BargeIn):
            await self._start_turn(message, writer)
        elif message.turn != self._turn:
            return
        elif isinstance(message, SpeechEnded):
            self._endpoint_us = message.endpoint_us
            await self._apply(VoiceInput.TURN_ENDED, writer)
        else:
            await self._apply(VoiceInput.REPLY_FINISHED, writer)

    async def _start_turn(
        self, message: SpeechStarted | BargeIn, writer: asyncio.StreamWriter
    ) -> None:
        """Begin the turn `message` names, if it is newer and the state allows a new turn."""
        if message.turn <= self._turn:
            return
        voice_input = (
            VoiceInput.ACTIVATE if isinstance(message, SpeechStarted) else VoiceInput.BARGE_IN
        )
        if (await self._apply(voice_input, writer)).accepted:
            self._turn = message.turn
            self._audio.clear()

    def _collect(self, chunk: AudioChunk) -> None:
        if self._state is not VoiceState.LISTENING or chunk.turn != self._turn:
            return
        if len(self._audio) + len(chunk.pcm) > MAX_TURN_AUDIO_BYTES:
            raise ProtocolError("turn audio exceeds the limit")
        self._audio += chunk.pcm

    async def _apply(self, voice_input: VoiceInput, writer: asyncio.StreamWriter) -> Transition:
        transition = step(self._state, voice_input)
        self._state = transition.after
        if transition.accepted and self._on_transition is not None:
            self._on_transition(transition)
        for effect in transition.effects:
            await self._carry_out(effect, writer)
        return transition

    async def _carry_out(self, effect: Effect, writer: asyncio.StreamWriter) -> None:
        match effect:
            case Effect.SUBMIT_TURN:
                self._submit(writer)
            case Effect.CANCEL_SPEECH if self._turn != _NO_TURN:
                await write_frame(writer, encode_frame(CancelSpeech(turn=self._turn)))
            case Effect.CANCEL_REPLY | Effect.CANCEL_ACTIONS:
                self._live = None
            case _:
                # CANCEL_SPEECH before any turn has nothing to cancel; OPEN_MIC and CLOSE_MIC
                # are the audio process's own effects.
                return

    def _submit(self, writer: asyncio.StreamWriter) -> None:
        ticket = _Ticket(self._turn)
        self._live = ticket
        timer = TurnTimer(self._clock, endpoint_us=self._endpoint_us)
        pcm = bytes(self._audio)
        self._audio.clear()
        task = asyncio.create_task(self._run_turn(ticket, pcm, timer, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _forget_conversation(self) -> None:
        """Return to idle after a disconnect; running turns lose the right to speak."""
        self._state = VoiceState.IDLE
        self._turn = _NO_TURN
        self._audio.clear()
        self._live = None

    async def _run_turn(
        self, ticket: _Ticket, pcm: bytes, timer: TurnTimer, writer: asyncio.StreamWriter
    ) -> None:
        outcome = await self._answer(ticket, pcm, timer, writer)
        try:
            await self._engines.recorder.record(TurnRecord(ticket.turn, outcome, timer.waterfall()))
        except OrvaneError as err:
            _log.warning("voice.turn_record_failed", reason=type(err).__name__)

    async def _answer(
        self, ticket: _Ticket, pcm: bytes, timer: TurnTimer, writer: asyncio.StreamWriter
    ) -> TurnOutcome:
        """Transcribe, respond and speak; return how the turn ended."""
        spoken = False
        try:
            transcript = await self._engines.stt.transcribe(pcm) if pcm else ""
            timer.mark(Stage.TRANSCRIBED)
            if self._live is not ticket:
                return TurnOutcome.ABANDONED
            reply = ""
            if transcript.strip():
                reply = await self._engines.responder.respond(transcript, timer)
            for sentence in split_sentences(reply):
                if self._live is not ticket:
                    return TurnOutcome.ABANDONED
                speech = await self._engines.tts.synthesize(sentence)
                for chunk in _chunks(ticket.turn, speech):
                    if self._live is not ticket:
                        return TurnOutcome.ABANDONED
                    await write_frame(writer, encode_frame(chunk))
                    if not spoken:
                        spoken = True
                        timer.mark(Stage.FIRST_AUDIO)
                        await self._apply(VoiceInput.FIRST_SENTENCE, writer)
        except ConnectionClosedError:
            return TurnOutcome.ABANDONED
        except OrvaneError as err:
            _log.warning("voice.turn_failed", reason=type(err).__name__)
            outcome = TurnOutcome.FAILED
        else:
            outcome = TurnOutcome.SPOKEN if spoken else TurnOutcome.SILENT
        if self._live is not ticket:
            return TurnOutcome.ABANDONED
        await self._finish_reply(ticket, writer, spoken=spoken)
        return outcome

    async def _finish_reply(
        self, ticket: _Ticket, writer: asyncio.StreamWriter, *, spoken: bool
    ) -> None:
        """Tell the audio process nothing more follows; a silent turn is over at once."""
        await write_frame(writer, encode_frame(ReplyEnded(turn=ticket.turn)))
        if not spoken:
            await self._apply(VoiceInput.REPLY_FINISHED, writer)
        self._live = None


def _chunks(turn: int, speech: bytes) -> list[AudioChunk]:
    """Split synthesized speech into frames; `AudioChunk` refuses partial samples."""
    if not speech:
        return []
    return [
        AudioChunk(turn=turn, pcm=speech[start : start + MAX_PCM_BYTES])
        for start in range(0, len(speech), MAX_PCM_BYTES)
    ]
