"""The audio process's side of the voice connection (ADR 0009, ADR 0014).

Two loops share a connection. One listens: it scores every microphone frame for speech,
decides when turns start and end, and sends a turn's audio, and only a turn's audio, to the
daemon. The other follows the daemon: it plays reply audio, cuts it when told to, and reports
when a finished reply has played.

Between the end of a user turn and the end of its reply, a reply is owed. A turn that starts
while one is owed interrupts it: playback is cut here at once, before the daemon hears of it,
and the daemon is sent `BargeIn` instead of `SpeechStarted`. Reply audio for any other turn is
stale (it was already in flight when the user interrupted) and is dropped.

The daemon also sends text to show (ADR 0015): the live transcript while the user speaks, the
final transcript, and each reply sentence. Text about any turn but the current ones is stale
and dropped too.

By default the microphone is push-to-talk (ADR 0016): turns start on the talk key, not on
ambient voice activity. While a reply is playing, voice activity can still barge in. The stop
key cuts playback and tells the daemon to cancel the reply and any actions. After a
reply finishes, ambient speech may start the next turn for 30 seconds (follow-up window).
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Final, Protocol, final

from orvane.action.errors import ExecutionError
from orvane.action.typing import DesktopTextTyper, TextTyper
from orvane.common.log import get_logger
from orvane.voice.errors import ConnectionClosedError
from orvane.voice.protocol import (
    MAX_PCM_BYTES,
    AudioChunk,
    AudioEvent,
    BargeIn,
    CancelSpeech,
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
from orvane.voice.transport import read_frame, write_frame
from orvane.voice.turn_detector import score_transcript
from orvane_audio.endpoint import EndpointConfig, Endpointer, TurnEnded, TurnStarted
from orvane_audio.shortcuts import MicMode, ShortcutEvent, ShortcutKind, ShortcutSource
from orvane_audio.vad import SpeechDetector

_log = get_logger(__name__)

FOLLOW_UP_S: Final = 30.0
"""Seconds of open listening after a reply, without needing the talk key (ADR 0016)."""


class Microphone(Protocol):
    """Captured audio, in detection frames."""

    def frames(self) -> AsyncIterator[bytes]:
        """Yield successive `FRAME_BYTES` frames of wire PCM, for as long as capture runs.

        Raises:
            AudioDeviceError: Capture stopped.
        """
        ...


class Speaker(Protocol):
    """Reply playback. Every method is called from the event loop."""

    @property
    def playing(self) -> bool:
        """Whether queued audio is still to be heard."""
        ...

    def play(self, pcm: bytes) -> None:
        """Queue wire PCM after whatever is already queued."""
        ...

    def cancel(self) -> None:
        """Silence playback now and drop everything queued."""
        ...

    async def drained(self) -> None:
        """Return once nothing is queued, whether it played or was cancelled."""
        ...


class Display(Protocol):
    """Shows the conversation as text. Every method is called from the event loop."""

    def partial(self, text: str) -> None:
        """Show what the user has said so far in the turn, replacing the last partial."""
        ...

    def final(self, text: str) -> None:
        """Show what the user said in the turn; empty if nothing was."""
        ...

    def reply(self, text: str) -> None:
        """Show the next sentence of the reply."""
        ...


@dataclass(frozen=True, slots=True)
class AudioDevices:
    """The microphone and speaker for one connection."""

    microphone: Microphone
    speaker: Speaker


@final
class AudioClient:
    """Serves voice connections one at a time; turn numbers keep rising across them."""

    def __init__(  # noqa: PLR0913
        self,
        detector: SpeechDetector,
        *,
        config: EndpointConfig,
        display: Display,
        mode: MicMode = MicMode.PTT,
        shortcuts: ShortcutSource | None = None,
        typer: TextTyper | None = None,
    ) -> None:
        """Bind the detector; nothing runs until `serve`.

        Args:
            detector: Scores frames for speech; runs off the event loop.
            config: When speech starts, interrupts and ends a turn.
            display: Shows the transcripts and replies the daemon sends.
            mode: Push-to-talk (default) or always-open voice activity.
            shortcuts: Talk and stop keys; required for push-to-talk to arm turns.
            typer: Types dictate finals into the focused app; defaults to desktop typer.
        """
        self._detector = detector
        self._config = config
        self._display = display
        self._mode = mode
        self._shortcuts = shortcuts
        self._typer: TextTyper = typer if typer is not None else DesktopTextTyper()
        self._last_turn = 0
        """Never reused, so no message from an earlier connection can match a later turn."""

    async def serve(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        devices: AudioDevices,
    ) -> None:
        """Run one connection until either loop stops, then stop the other.

        Args:
            reader: Frames from the daemon.
            writer: Frames to the daemon.
            devices: The microphone and speaker, opened for this connection.

        Raises:
            ConnectionClosedError: The daemon closed the connection.
            ProtocolError: The daemon sent a malformed frame.
            VoiceError: The microphone or the detector failed.
        """
        self._detector.reset()
        connection = _Connection(
            writer,
            devices,
            _Shared(
                self._detector,
                self._config,
                self._display,
                self._next_turn,
                self._mode,
                self._shortcuts,
                self._typer,
            ),
        )
        try:
            await connection.run(reader)
        finally:
            devices.speaker.cancel()
            self._detector.reset()

    def _next_turn(self) -> int:
        self._last_turn += 1
        return self._last_turn


@dataclass(frozen=True, slots=True)
class _Shared:
    """What every connection borrows from the client."""

    detector: SpeechDetector
    config: EndpointConfig
    display: Display
    next_turn: Callable[[], int]
    mode: MicMode
    shortcuts: ShortcutSource | None
    typer: TextTyper


@final
class _Connection:
    """The state of one connection: endpointing, the pre-roll and the reply owed."""

    def __init__(
        self,
        writer: asyncio.StreamWriter,
        devices: AudioDevices,
        shared: _Shared,
    ) -> None:
        self._writer = writer
        self._microphone = devices.microphone
        self._speaker = devices.speaker
        self._display = shared.display
        self._detector = shared.detector
        self._next_turn = shared.next_turn
        self._mode = shared.mode
        self._shortcuts = shared.shortcuts
        self._typer = shared.typer
        self._config = shared.config
        self._endpointer = Endpointer(shared.config)
        self._preroll: deque[bytes] = deque(maxlen=shared.config.preroll_frames)
        self._turn: int | None = None
        """The turn being spoken, while the endpointer is in one."""
        self._reply_turn: int | None = None
        """The turn whose reply is owed, from its end until that reply has played or is cut."""
        self._ptt_held = False
        """Talk key is down (portal) or toggled on (terminal)."""
        self._dictate = False
        """Dictate key is down: the next final transcript is typed into the focused app."""
        self._follow_up_until: float | None = None
        """Monotonic deadline while ambient speech may start a turn after a reply."""
        self._finishing: set[asyncio.Task[None]] = set()
        self._outbox = asyncio.Lock()

    async def run(self, reader: asyncio.StreamReader) -> None:
        listen = asyncio.create_task(self._listen())
        follow = asyncio.create_task(self._follow(reader))
        keys = asyncio.create_task(self._watch_keys())
        try:
            done, _ = await asyncio.wait(
                {listen, follow, keys}, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            await _cancel({listen, follow, keys, *self._finishing})
        for task in done:
            task.result()

    async def _watch_keys(self) -> None:
        if self._shortcuts is None:
            await asyncio.Event().wait()
            return
        async for event in self._shortcuts.events():
            await self._on_shortcut(event)

    async def _on_shortcut(self, event: ShortcutEvent) -> None:
        match event.kind:
            case ShortcutKind.PTT_DOWN:
                self._ptt_held = True
                self._dictate = False
                if self._turn is None:
                    await self._start_turn()
            case ShortcutKind.PTT_UP:
                self._ptt_held = False
                if self._turn is not None:
                    await self._end_turn(self._turn, TurnEnded(endpoint_us=0))
            case ShortcutKind.DICTATE_DOWN:
                self._dictate = True
                self._ptt_held = True
                if self._turn is None:
                    await self._start_turn()
            case ShortcutKind.DICTATE_UP:
                self._ptt_held = False
                if self._turn is not None:
                    await self._end_turn(self._turn, TurnEnded(endpoint_us=0))
            case ShortcutKind.STOP:
                await self._stop()

    def _in_follow_up(self) -> bool:
        """Whether ambient speech may activate a turn without the talk key."""
        return self._follow_up_until is not None and time.monotonic() < self._follow_up_until

    def _arm_follow_up(self) -> None:
        self._follow_up_until = time.monotonic() + FOLLOW_UP_S

    def _clear_follow_up(self) -> None:
        self._follow_up_until = None

    async def _stop(self) -> None:
        """Cut playback and tell the daemon; recognised without any model (ADR 0016)."""
        self._speaker.cancel()
        self._ptt_held = False
        turn = (
            self._turn
            if self._turn is not None
            else (self._reply_turn if self._reply_turn is not None else 0)
        )
        self._turn = None
        self._reply_turn = None
        self._clear_follow_up()
        self._endpointer.reset()
        await self._send(StopHeard(turn=turn))

    async def _listen(self) -> None:
        async for frame in self._microphone.frames():
            probability = await self._score(frame)
            playing = self._speaker.playing
            event = self._endpointer.push(probability, playing=playing)
            if self._turn is not None:
                await self._send(AudioChunk(turn=self._turn, pcm=frame))
                if self._mode is MicMode.OPEN and isinstance(event, TurnEnded):
                    await self._end_turn(self._turn, event)
                continue
            self._preroll.append(frame)
            if not isinstance(event, TurnStarted):
                continue
            # Push-to-talk: ambient speech starts a turn only to barge in, or in the
            # follow-up window after a reply (blueprint feature 13).
            if self._mode is MicMode.PTT and not playing and not self._in_follow_up():
                continue
            await self._start_turn()

    async def _score(self, frame: bytes) -> float:
        """Score `frame` off the loop; if cancelled, wait for the model call to finish first.

        A thread cannot be interrupted, and the detector is reset when the connection ends, so
        it must not still be scoring by then.
        """
        scoring = asyncio.ensure_future(asyncio.to_thread(self._detector.probability, frame))
        try:
            return await asyncio.shield(scoring)
        except asyncio.CancelledError:
            await asyncio.wait({scoring})
            raise

    async def _start_turn(self) -> None:
        self._clear_follow_up()
        turn = self._next_turn()
        self._turn = turn
        start: AudioEvent
        if self._reply_turn is None:
            start = SpeechStarted(turn=turn)
        else:
            self._speaker.cancel()
            self._reply_turn = None
            start = BargeIn(turn=turn)
        await self._send(start)
        preroll = b"".join(self._preroll)
        self._preroll.clear()
        for offset in range(0, len(preroll), MAX_PCM_BYTES):
            await self._send(AudioChunk(turn=turn, pcm=preroll[offset : offset + MAX_PCM_BYTES]))

    async def _end_turn(self, turn: int, ended: TurnEnded) -> None:
        self._turn = None
        self._reply_turn = turn
        self._endpointer.reset()
        await self._send(SpeechEnded(turn=turn, endpoint_us=ended.endpoint_us))

    async def _follow(self, reader: asyncio.StreamReader) -> None:
        while True:
            header, body = await read_frame(reader)
            message = decode_from_daemon(header, body)
            if isinstance(message, TranscriptPartial):
                await self._on_partial(message)
                continue
            if message.turn != self._reply_turn:
                continue
            await self._on_reply_message(message)

    async def _on_partial(self, message: TranscriptPartial) -> None:
        if message.turn not in {self._turn, self._reply_turn}:
            return
        self._display.partial(message.text)
        if message.turn == self._turn:
            hint = score_transcript(message.text)
            self._endpointer.set_extra_end_frames(hint.extra_end_frames)

    async def _on_reply_message(
        self,
        message: TranscriptFinal | ReplyText | AudioChunk | CancelSpeech | ReplyEnded,
    ) -> None:
        if isinstance(message, TranscriptFinal):
            self._display.final(message.text)
            if self._dictate and message.text.strip():
                await self._type_dictation(message.text)
                self._dictate = False
            return
        if isinstance(message, ReplyText):
            if not self._dictate:
                self._display.reply(message.text)
            return
        if isinstance(message, AudioChunk):
            if not self._dictate:
                self._speaker.play(message.pcm)
            return
        if isinstance(message, CancelSpeech):
            self._speaker.cancel()
            self._reply_turn = None
            return
        await self._reply_ended(message.turn)

    async def _type_dictation(self, text: str) -> None:
        """Type `text` into the focused app; the dictate key authorized it (feature 19)."""
        try:
            await self._typer.type_text(text)
        except ExecutionError as err:
            _log.warning("audio.dictate_failed", reason=type(err).__name__)

    async def _reply_ended(self, turn: int) -> None:
        """Report the reply played: now if nothing is queued, else once the queue drains."""
        if not self._speaker.playing:
            self._reply_turn = None
            self._arm_follow_up()
            await self._send(PlaybackFinished(turn=turn))
            return
        task = asyncio.create_task(self._finish_when_drained(turn))
        self._finishing.add(task)
        task.add_done_callback(self._finishing.discard)

    async def _finish_when_drained(self, turn: int) -> None:
        """Report the reply once heard; a broken connection is the follow loop's to report."""
        await self._speaker.drained()
        if self._reply_turn != turn:
            return
        self._reply_turn = None
        self._arm_follow_up()
        with suppress(ConnectionClosedError):
            await self._send(PlaybackFinished(turn=turn))

    async def _send(self, message: AudioEvent | AudioChunk) -> None:
        async with self._outbox:
            await write_frame(self._writer, encode_frame(message))


async def _cancel(tasks: set[asyncio.Task[None]]) -> None:
    """Cancel `tasks` and wait until every one has stopped."""
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.wait(tasks)
