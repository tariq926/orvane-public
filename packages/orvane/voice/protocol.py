"""The wire protocol between the audio process and the daemon (blueprint section 5.2, U18).

The audio process captures and plays sound, detects voice activity (its only model is the small
Silero detector, ADR 0014), and cuts playback on barge-in or "stop". Transcription and
synthesis happen behind the daemon. So the microphone's audio travels to the daemon, and
synthesized speech travels back, as raw PCM; everything else is a small JSON control message.
The daemon also sends text for the audio process to show: the live and final transcript of the
user's turn and each reply sentence (ADR 0015).

A frame is a 5-byte header (a 4-byte big-endian body length, then one `FrameKind` byte)
followed by the body:

- `CONTROL`: UTF-8 JSON with the protocol version `v`, the `turn` and a `type`.
- `AUDIO`: the turn as an 8-byte big-endian integer, then PCM in `PCM_FORMAT`.

Every message names its `turn`, so either side can drop traffic about a turn that a barge-in or
"stop" has already abandoned. The two directions are separate vocabularies: a decoder accepts
only what its peer may send, so the audio process cannot, for example, issue a daemon command.

Validation is strict and closed: unknown fields, unknown types, other versions and coerced
values are refused, and lengths are checked from the header before a body is read. Refusals
never quote the frame, because it may hold the user's speech.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from orvane.voice.errors import ProtocolError

PROTOCOL_VERSION: Final = 1
PCM_FORMAT: Final = "s16le, mono, 16000 Hz"
"""The only sample format on the wire, in both directions; adapters resample at the edges."""
SAMPLE_RATE: Final = 16_000
SAMPLE_BYTES: Final = 2
BYTES_PER_SECOND: Final = SAMPLE_RATE * SAMPLE_BYTES

HEADER_BYTES: Final = 5
_LENGTH_BYTES: Final = 4
_TURN_BYTES: Final = 8

MAX_TURN: Final = 2**63 - 1
MAX_CONTROL_BODY_BYTES: Final = 4 * 1024
"""Control messages are at most a few hundred characters of display text; nothing near this."""
MAX_AUDIO_BODY_BYTES: Final = _TURN_BYTES + BYTES_PER_SECOND
"""One second of audio per frame, far more than the 20 ms chunks a real peer sends."""
MAX_PCM_BYTES: Final = MAX_AUDIO_BODY_BYTES - _TURN_BYTES
MAX_ENDPOINT_US: Final = 10_000_000
"""Endpoint detection waits well under a second; ten is generous for a slow machine."""
MAX_TEXT_CHARS: Final = 500
"""Longest display text in one control message; with JSON escaping it stays under the limit."""

_STRICT: Final = ConfigDict(frozen=True, extra="forbid", strict=True)


class FrameKind(IntEnum):
    """What a frame's body holds."""

    CONTROL = 1
    AUDIO = 2


_KINDS: Final = {kind.value: kind for kind in FrameKind}

_MAX_BODY: Final = {
    FrameKind.CONTROL: MAX_CONTROL_BODY_BYTES,
    FrameKind.AUDIO: MAX_AUDIO_BODY_BYTES,
}


@dataclass(frozen=True, slots=True)
class FrameHeader:
    """A parsed frame header.

    Attributes:
        kind: What the body holds.
        length: The body length in bytes.
    """

    kind: FrameKind
    length: int


@dataclass(frozen=True, slots=True)
class AudioChunk:
    """A run of PCM samples for one turn: microphone audio, or speech to play.

    Attributes:
        turn: The turn the audio belongs to.
        pcm: Whole samples in `PCM_FORMAT`; at least one, at most one second.
    """

    turn: int
    pcm: bytes

    def __post_init__(self) -> None:
        """Refuse chunks no peer may send, so an invalid one is never built or encoded."""
        if not 0 <= self.turn <= MAX_TURN:
            raise ProtocolError("audio chunk turn is out of range")
        if not self.pcm or len(self.pcm) % SAMPLE_BYTES:
            raise ProtocolError("audio chunk must hold whole 16-bit samples")
        if len(self.pcm) > MAX_PCM_BYTES:
            raise ProtocolError("audio chunk is longer than one frame allows")


class _Control(BaseModel):
    """Fields every control message carries."""

    model_config = _STRICT

    v: int = Field(default=PROTOCOL_VERSION, ge=PROTOCOL_VERSION, le=PROTOCOL_VERSION)
    """A strict int rather than `Literal[1]`, which would also accept JSON `true`."""
    turn: int = Field(ge=0, le=MAX_TURN)


class SpeechStarted(_Control):
    """Push-to-talk opened the microphone, or voice activity began; starts a turn."""

    type: Literal["speech_started"] = "speech_started"


class SpeechEnded(_Control):
    """Voice activity detection judged the turn finished; no more audio follows for it."""

    type: Literal["speech_ended"] = "speech_ended"
    endpoint_us: int = Field(ge=0, le=MAX_ENDPOINT_US)
    """Microseconds from the user's last speech to declaring the turn over."""


class BargeIn(_Control):
    """The user spoke over the reply; the audio process has already cut playback.

    `turn` is the new turn the interruption starts, so it is greater than the interrupted one.
    """

    type: Literal["barge_in"] = "barge_in"


class StopHeard(_Control):
    """The user asked to stop (the stop key, today); the audio process has already gone quiet."""

    type: Literal["stop_heard"] = "stop_heard"


class PlaybackFinished(_Control):
    """Every audio chunk the daemon sent for the turn has been played."""

    type: Literal["playback_finished"] = "playback_finished"


class CancelSpeech(_Control):
    """Cut playback and drop every queued chunk for the turn."""

    type: Literal["cancel_speech"] = "cancel_speech"


class ReplyEnded(_Control):
    """No more audio follows for the turn; report `playback_finished` once it has played."""

    type: Literal["reply_ended"] = "reply_ended"


class TranscriptPartial(_Control):
    """What the user has said so far in the turn, for display while they speak (ADR 0015)."""

    type: Literal["transcript_partial"] = "transcript_partial"
    text: str = Field(max_length=MAX_TEXT_CHARS)


class TranscriptFinal(_Control):
    """What the user said in the turn, once it ended; replaces any partial text."""

    type: Literal["transcript_final"] = "transcript_final"
    text: str = Field(max_length=MAX_TEXT_CHARS)


class ReplyText(_Control):
    """A sentence of the reply, sent just before its audio, for display."""

    type: Literal["reply_text"] = "reply_text"
    text: str = Field(max_length=MAX_TEXT_CHARS)


AudioEvent = Annotated[
    SpeechStarted | SpeechEnded | BargeIn | StopHeard | PlaybackFinished,
    Field(discriminator="type"),
]
"""Control messages the audio process sends."""

DaemonCommand = Annotated[
    CancelSpeech | ReplyEnded | TranscriptPartial | TranscriptFinal | ReplyText,
    Field(discriminator="type"),
]
"""Control messages the daemon sends."""

_AUDIO_EVENTS: Final[TypeAdapter[AudioEvent]] = TypeAdapter(AudioEvent)
_DAEMON_COMMANDS: Final[TypeAdapter[DaemonCommand]] = TypeAdapter(DaemonCommand)


def encode_frame(message: AudioEvent | DaemonCommand | AudioChunk) -> bytes:
    """Serialise one message as a frame.

    Args:
        message: A valid message; its constructor has already enforced every limit.

    Returns:
        The header followed by the body.
    """
    if isinstance(message, AudioChunk):
        kind = FrameKind.AUDIO
        body = message.turn.to_bytes(_TURN_BYTES, "big") + message.pcm
    else:
        kind = FrameKind.CONTROL
        body = message.model_dump_json().encode("utf-8")
    return len(body).to_bytes(_LENGTH_BYTES, "big") + bytes([kind]) + body


def read_frame_header(header: bytes) -> FrameHeader:
    """Parse a frame header, so a bad frame is refused before its body is read.

    Args:
        header: Exactly `HEADER_BYTES` bytes.

    Returns:
        The frame's kind and a body length within that kind's limit.

    Raises:
        ProtocolError: The header has the wrong size, an unknown kind, or an empty or
            oversized body length.
    """
    if len(header) != HEADER_BYTES:
        raise ProtocolError("voice frame header has the wrong size")
    kind = _KINDS.get(header[_LENGTH_BYTES])
    if kind is None:
        raise ProtocolError("voice frame kind is unknown")
    length = int.from_bytes(header[:_LENGTH_BYTES], "big")
    if not 0 < length <= _MAX_BODY[kind]:
        raise ProtocolError("voice frame length is out of range")
    return FrameHeader(kind, length)


def decode_from_audio(header: FrameHeader, body: bytes) -> AudioEvent | AudioChunk:
    """Parse a frame the audio process sent.

    Args:
        header: The frame's parsed header.
        body: Exactly `header.length` bytes.

    Returns:
        The validated event or microphone audio.

    Raises:
        ProtocolError: The frame is not something the audio process may send.
    """
    _require_length(header, body)
    if header.kind is FrameKind.AUDIO:
        return _decode_audio(body)
    try:
        event: AudioEvent | None = _AUDIO_EVENTS.validate_json(body)
    except ValidationError:
        event = None
    if event is None:
        raise ProtocolError("malformed or unsupported message from the audio process")
    return event


def decode_from_daemon(header: FrameHeader, body: bytes) -> DaemonCommand | AudioChunk:
    """Parse a frame the daemon sent.

    Args:
        header: The frame's parsed header.
        body: Exactly `header.length` bytes.

    Returns:
        The validated command or speech to play.

    Raises:
        ProtocolError: The frame is not something the daemon may send.
    """
    _require_length(header, body)
    if header.kind is FrameKind.AUDIO:
        return _decode_audio(body)
    try:
        command: DaemonCommand | None = _DAEMON_COMMANDS.validate_json(body)
    except ValidationError:
        command = None
    if command is None:
        raise ProtocolError("malformed or unsupported message from the daemon")
    return command


def _require_length(header: FrameHeader, body: bytes) -> None:
    if len(body) != header.length:
        raise ProtocolError("voice frame body does not match its header")


def _decode_audio(body: bytes) -> AudioChunk:
    if len(body) <= _TURN_BYTES:
        raise ProtocolError("audio frame holds no samples")
    return AudioChunk(turn=int.from_bytes(body[:_TURN_BYTES], "big"), pcm=body[_TURN_BYTES:])
