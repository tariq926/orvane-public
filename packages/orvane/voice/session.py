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

For display, the session also sends what the user has said so far while they speak, the final
transcript once the turn ends, and each reply sentence as it is spoken (ADR 0015). That text
goes only to the audio process; it is never logged.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final, final

from orvane.common.clock import MonotonicClock
from orvane.common.errors import OrvaneError
from orvane.common.log import get_logger
from orvane.voice.errors import ConnectionClosedError, ProtocolError
from orvane.voice.latency import Stage, TurnTimer
from orvane.voice.live_transcript import PARTIAL_INTERVAL_S, display_text, stream_partials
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
    DaemonCommand,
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
from orvane.voice.state import Effect, Transition, VoiceInput, VoiceState, step
from orvane.voice.streaming_stt import OnlineEngine, StreamingPartialSession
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
    streaming: OnlineEngine | None = None
    """When set, live partials feed this online recognizer instead of re-transcribing."""
    halt: Callable[[], Awaitable[None]] | None = None
    """Called when the stop key is pressed, to stop everything else too (the kill switch)."""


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
        partial_interval_s: float = PARTIAL_INTERVAL_S,
    ) -> None:
        """Start idle.

        Args:
            engines: Transcription, synthesis, the responder and the turn recorder.
            clock: Times each turn's stages.
            on_transition: Called after every accepted state change, for example to show the
                state in the HUD. It runs on the event loop and must return quickly.
            partial_interval_s: Seconds between live transcripts while the user speaks.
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
        self._partial_interval_s = partial_interval_s
        self._partials: asyncio.Task[None] | None = None
        self._stt_lock = asyncio.Lock()
        """Held for each transcription until its worker thread finishes, even if cancelled."""
        self._writer: asyncio.StreamWriter | None = None
        """The connected audio process, so a stop from elsewhere can silence it."""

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
        self._writer = writer
        try:
            while True:
                message = decode_from_audio(*await read_frame(reader))
                await self._receive(message, writer)
        finally:
            if self._writer is writer:
                self._writer = None
            self._forget_conversation()

    async def stop(self) -> None:
        """Silence speech and drop the current turn now, as the stop key does.

        For stops that did not come from the audio process (a typed panic, say). It does not
        call `halt`: the caller is already stopping everything else. With no audio process
        connected there is nothing to silence.
        """
        if self._writer is not None:
            await self._apply(VoiceInput.STOP, self._writer)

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
            if self._engines.halt is not None:
                await self._engines.halt()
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
            self._stop_partials()
            self._turn = message.turn
            self._audio.clear()
            self._start_partials(message.turn, writer)

    def _start_partials(self, turn: int, writer: asyncio.StreamWriter) -> None:
        async def send(text: str) -> None:
            if self._turn == turn and self._state is VoiceState.LISTENING:
                await write_frame(writer, encode_frame(TranscriptPartial(turn=turn, text=text)))

        feeder = (
            StreamingPartialSession(self._engines.streaming)
            if self._engines.streaming is not None
            else None
        )
        self._partials = asyncio.create_task(
            stream_partials(
                self._audio,
                self._transcribe,
                send,
                interval_s=self._partial_interval_s,
                feeder=feeder,
            )
        )

    def _stop_partials(self) -> None:
        if self._partials is not None:
            self._partials.cancel()
            self._partials = None

    async def _transcribe(self, pcm: bytes) -> str:
        """Transcribe with the engine to itself; a cancelled call still holds it until done."""
        async with self._stt_lock:
            job = asyncio.ensure_future(self._engines.stt.transcribe(pcm))
            try:
                return await asyncio.shield(job)
            except asyncio.CancelledError:
                await asyncio.wait({job})
                raise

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
                self._stop_partials()
                self._submit(writer)
            case Effect.CLOSE_MIC:
                self._stop_partials()
            case Effect.CANCEL_SPEECH if self._turn != _NO_TURN:
                await write_frame(writer, encode_frame(CancelSpeech(turn=self._turn)))
            case Effect.CANCEL_REPLY | Effect.CANCEL_ACTIONS:
                self._live = None
            case _:
                # CANCEL_SPEECH before any turn has nothing to cancel; OPEN_MIC is the audio
                # process's own effect.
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
        self._stop_partials()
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
            transcript = await self._transcribe(pcm) if pcm else ""
            timer.mark(Stage.TRANSCRIBED)
            if self._live is not ticket:
                return TurnOutcome.ABANDONED
            text = display_text(transcript)
            await self._send_text(writer, TranscriptFinal(turn=ticket.turn, text=text))
            if transcript.strip():
                async for sentence in self._engines.responder.stream(transcript, timer):
                    if self._live is not ticket:
                        return TurnOutcome.ABANDONED
                    speech = await self._engines.tts.synthesize(sentence)
                    for index, chunk in enumerate(_chunks(ticket.turn, speech)):
                        if self._live is not ticket:
                            return TurnOutcome.ABANDONED
                        if index == 0:
                            text = display_text(sentence)
                            await self._send_text(writer, ReplyText(turn=ticket.turn, text=text))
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

    async def _send_text(self, writer: asyncio.StreamWriter, message: DaemonCommand) -> None:
        await write_frame(writer, encode_frame(message))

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
