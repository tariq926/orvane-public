"""The audio process <-> daemon wire protocol (blueprint section 5.2, U18)."""

from __future__ import annotations

import contextlib
import json

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from orvane.voice.errors import ProtocolError
from orvane.voice.protocol import (
    HEADER_BYTES,
    MAX_AUDIO_BODY_BYTES,
    MAX_CONTROL_BODY_BYTES,
    MAX_TEXT_CHARS,
    MAX_TURN,
    AudioChunk,
    BargeIn,
    CancelSpeech,
    FrameHeader,
    FrameKind,
    PlaybackFinished,
    ReplyEnded,
    ReplyText,
    SpeechEnded,
    SpeechStarted,
    StopHeard,
    TranscriptFinal,
    TranscriptPartial,
    decode_from_audio,
    decode_from_daemon,
    encode_frame,
    read_frame_header,
)
from tests.assertions import assert_unchained

_SILENCE_20MS = bytes(640)


def _split(frame: bytes) -> tuple[FrameHeader, bytes]:
    header = read_frame_header(frame[:HEADER_BYTES])
    body = frame[HEADER_BYTES:]
    assert len(body) == header.length
    return header, body


def _control(document: object) -> tuple[FrameHeader, bytes]:
    body = json.dumps(document).encode()
    return FrameHeader(FrameKind.CONTROL, len(body)), body


@pytest.mark.parametrize(
    "message",
    [
        SpeechStarted(turn=1),
        SpeechEnded(turn=1, endpoint_us=180_000),
        BargeIn(turn=2),
        StopHeard(turn=3),
        PlaybackFinished(turn=4),
        AudioChunk(turn=5, pcm=_SILENCE_20MS),
    ],
)
def test_messages_from_the_audio_process_round_trip(
    message: SpeechStarted | SpeechEnded | BargeIn | StopHeard | PlaybackFinished | AudioChunk,
) -> None:
    assert decode_from_audio(*_split(encode_frame(message))) == message


@pytest.mark.parametrize(
    "message",
    [
        CancelSpeech(turn=1),
        ReplyEnded(turn=1),
        TranscriptPartial(turn=1, text="make a fol"),
        TranscriptFinal(turn=1, text="make a folder called notes"),
        TranscriptFinal(turn=1, text=""),
        ReplyText(turn=1, text="Done. Ça marche \u2014 \U0001f4c1"),
        AudioChunk(turn=1, pcm=b"\x01\x02" * 100),
    ],
)
def test_messages_from_the_daemon_round_trip(
    message: CancelSpeech
    | ReplyEnded
    | TranscriptPartial
    | TranscriptFinal
    | ReplyText
    | AudioChunk,
) -> None:
    assert decode_from_daemon(*_split(encode_frame(message))) == message


_TEXT_MESSAGES = (TranscriptPartial, TranscriptFinal, ReplyText)


@pytest.mark.parametrize("message_type", _TEXT_MESSAGES)
@pytest.mark.parametrize("character", ["\x00", '"', "\\", "\U0001f4c1", "\u2028"])
def test_the_longest_text_fits_a_control_frame_however_it_escapes(
    message_type: type[TranscriptPartial | TranscriptFinal | ReplyText], character: str
) -> None:
    message = message_type(turn=MAX_TURN, text=character * MAX_TEXT_CHARS)

    header, _body = _split(encode_frame(message))

    assert header.length <= MAX_CONTROL_BODY_BYTES
    assert decode_from_daemon(*_split(encode_frame(message))) == message


@pytest.mark.parametrize("message_type", _TEXT_MESSAGES)
def test_text_longer_than_the_limit_is_refused(
    message_type: type[TranscriptPartial | TranscriptFinal | ReplyText],
) -> None:
    long_text = "a" * (MAX_TEXT_CHARS + 1)
    with pytest.raises(ProtocolError):
        decode_from_daemon(
            *_control(
                {"v": 1, "turn": 1, "type": message_type(turn=1, text="").type, "text": long_text}
            )
        )


@pytest.mark.parametrize("message_type", _TEXT_MESSAGES)
def test_display_text_is_not_accepted_from_the_audio_process(
    message_type: type[TranscriptPartial | TranscriptFinal | ReplyText],
) -> None:
    with pytest.raises(ProtocolError):
        decode_from_audio(*_split(encode_frame(message_type(turn=1, text="hi"))))


def test_control_frames_carry_the_protocol_version_as_json() -> None:
    header, body = _split(encode_frame(StopHeard(turn=0)))

    assert header.kind is FrameKind.CONTROL
    assert json.loads(body) == {"v": 1, "turn": 0, "type": "stop_heard"}


def test_audio_frames_carry_the_turn_then_raw_pcm() -> None:
    header, body = _split(encode_frame(AudioChunk(turn=7, pcm=b"\x10\x00")))

    assert header.kind is FrameKind.AUDIO
    assert body == (7).to_bytes(8, "big") + b"\x10\x00"


def test_a_daemon_command_is_not_accepted_from_the_audio_process() -> None:
    with pytest.raises(ProtocolError):
        decode_from_audio(*_split(encode_frame(CancelSpeech(turn=1))))


def test_an_audio_event_is_not_accepted_from_the_daemon() -> None:
    with pytest.raises(ProtocolError):
        decode_from_daemon(*_split(encode_frame(BargeIn(turn=1))))


@pytest.mark.parametrize(
    "document",
    [
        {"v": 2, "turn": 1, "type": "stop_heard"},
        {"v": True, "turn": 1, "type": "stop_heard"},
        {"v": 1, "turn": -1, "type": "stop_heard"},
        {"v": 1, "turn": MAX_TURN + 1, "type": "stop_heard"},
        {"v": 1, "turn": "1", "type": "stop_heard"},
        {"v": 1, "turn": 1.0, "type": "stop_heard"},
        {"v": 1, "turn": 1, "type": "stop_heard", "transcript": "hello"},
        {"v": 1, "turn": 1, "type": "unknown"},
        {"v": 1, "turn": 1},
        {"v": 1, "turn": 1, "type": "speech_ended"},
        {"v": 1, "turn": 1, "type": "speech_ended", "endpoint_us": -1},
        {"v": 1, "turn": 1, "type": "speech_ended", "endpoint_us": 10_000_001},
        [],
    ],
)
def test_malformed_control_messages_are_refused(document: object) -> None:
    with pytest.raises(ProtocolError):
        decode_from_audio(*_control(document))


def test_refusals_are_unchained_and_never_quote_the_frame() -> None:
    private = "my bank pin is 4921"

    with pytest.raises(ProtocolError) as caught:
        decode_from_audio(*_control({"v": 1, "turn": 1, "type": "barge_in", "x": private}))

    assert_unchained(caught.value, private)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"\x00" * 7,
        (1).to_bytes(8, "big"),
        (1).to_bytes(8, "big") + b"\x00",
        (MAX_TURN + 1).to_bytes(8, "big") + b"\x00\x00",
    ],
)
def test_malformed_audio_frames_are_refused(body: bytes) -> None:
    with pytest.raises(ProtocolError):
        decode_from_audio(FrameHeader(FrameKind.AUDIO, len(body)), body)


@pytest.mark.parametrize(
    ("turn", "pcm"),
    [
        (-1, b"\x00\x00"),
        (MAX_TURN + 1, b"\x00\x00"),
        (1, b""),
        (1, b"\x00"),
        (1, bytes(MAX_AUDIO_BODY_BYTES)),
    ],
)
def test_invalid_audio_chunks_cannot_be_built(turn: int, pcm: bytes) -> None:
    with pytest.raises(ProtocolError):
        AudioChunk(turn=turn, pcm=pcm)


def test_a_body_that_disagrees_with_its_header_is_refused() -> None:
    header, body = _split(encode_frame(BargeIn(turn=1)))

    with pytest.raises(ProtocolError):
        decode_from_audio(FrameHeader(header.kind, header.length + 1), body)


@pytest.mark.parametrize(
    "header",
    [b"", b"\x00\x00\x00\x01", b"\x00\x00\x00\x00\x01\x00"],
)
def test_a_header_of_the_wrong_size_is_refused(header: bytes) -> None:
    with pytest.raises(ProtocolError):
        read_frame_header(header)


def _header(length: int, kind: int) -> bytes:
    return length.to_bytes(4, "big") + bytes([kind])


@pytest.mark.parametrize(
    "header",
    [
        _header(0, FrameKind.CONTROL),
        _header(MAX_CONTROL_BODY_BYTES + 1, FrameKind.CONTROL),
        _header(MAX_AUDIO_BODY_BYTES + 1, FrameKind.AUDIO),
        _header(10, 0),
        _header(10, 3),
    ],
)
def test_headers_with_a_bad_length_or_kind_are_refused_before_the_body_is_read(
    header: bytes,
) -> None:
    with pytest.raises(ProtocolError):
        read_frame_header(header)


def test_the_largest_frames_of_each_kind_are_accepted() -> None:
    assert read_frame_header(_header(MAX_CONTROL_BODY_BYTES, FrameKind.CONTROL)) == FrameHeader(
        FrameKind.CONTROL, MAX_CONTROL_BODY_BYTES
    )
    assert read_frame_header(_header(MAX_AUDIO_BODY_BYTES, FrameKind.AUDIO)) == FrameHeader(
        FrameKind.AUDIO, MAX_AUDIO_BODY_BYTES
    )


def test_the_largest_audio_chunk_fits_in_one_frame() -> None:
    pcm = bytes(MAX_AUDIO_BODY_BYTES - 8)

    header, _body = _split(encode_frame(AudioChunk(turn=MAX_TURN, pcm=pcm)))

    assert header.length == MAX_AUDIO_BODY_BYTES


@settings(max_examples=300)
@given(st.sampled_from(list(FrameKind)), st.binary(max_size=512))
def test_decoding_arbitrary_bodies_only_ever_raises_protocol_error(
    kind: FrameKind, body: bytes
) -> None:
    for decode in (decode_from_audio, decode_from_daemon):
        with contextlib.suppress(ProtocolError):
            decode(FrameHeader(kind, len(body)), body)


@settings(max_examples=200)
@given(st.binary(min_size=HEADER_BYTES, max_size=HEADER_BYTES))
def test_parsing_arbitrary_headers_only_ever_raises_protocol_error(header: bytes) -> None:
    with contextlib.suppress(ProtocolError):
        read_frame_header(header)


@settings(max_examples=200)
@given(
    st.integers(min_value=0, max_value=MAX_TURN),
    st.binary(min_size=1, max_size=(MAX_AUDIO_BODY_BYTES - 8) // 2).map(lambda raw: raw + raw),
)
def test_any_valid_audio_chunk_round_trips(turn: int, pcm: bytes) -> None:
    chunk = AudioChunk(turn=turn, pcm=pcm)

    assert decode_from_audio(*_split(encode_frame(chunk))) == chunk
