"""Frames between the daemon and the text to speech worker: round trips and enforced limits."""

from __future__ import annotations

import asyncio
import io
import struct

import pytest

from orvane.voice.errors import ProtocolError
from orvane.voice.tts_pipe import (
    MAX_AUDIO_FRAME_BYTES,
    MAX_SENTENCE_BYTES,
    PIPE_HEADER_BYTES,
    PipeKind,
    encode_pipe_frame,
    parse_pipe_header,
    read_pipe_frame,
    read_pipe_frame_from,
)

_FRAMES = [
    (PipeKind.READY, b""),
    (PipeKind.SPEAK, "Café at noon.".encode()),
    (PipeKind.AUDIO, b"\x01\x00\xff\x7f"),
    (PipeKind.END, b""),
    (PipeKind.FAILED, b""),
]


def _header(kind: int, length: int) -> bytes:
    return struct.pack(">BI", kind, length)


def _reader(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


# Encoding


def test_a_frame_is_a_kind_a_big_endian_length_and_the_body() -> None:
    assert encode_pipe_frame(PipeKind.SPEAK, b"hi") == b"\x02\x00\x00\x00\x02hi"
    assert len(encode_pipe_frame(PipeKind.READY)) == PIPE_HEADER_BYTES


@pytest.mark.parametrize(
    ("kind", "body"),
    [
        (PipeKind.READY, b"x"),
        (PipeKind.END, b"x"),
        (PipeKind.FAILED, b"why it failed"),
        (PipeKind.SPEAK, b"a" * (MAX_SENTENCE_BYTES + 1)),
        (PipeKind.AUDIO, bytes(MAX_AUDIO_FRAME_BYTES + 2)),
        (PipeKind.AUDIO, b""),
        (PipeKind.AUDIO, b"\x01\x00\x02"),
    ],
)
def test_bodies_outside_their_kinds_limits_are_refused(kind: PipeKind, body: bytes) -> None:
    with pytest.raises(ProtocolError):
        encode_pipe_frame(kind, body)


def test_the_limits_themselves_are_allowed() -> None:
    encode_pipe_frame(PipeKind.SPEAK, b"a" * MAX_SENTENCE_BYTES)
    encode_pipe_frame(PipeKind.AUDIO, bytes(MAX_AUDIO_FRAME_BYTES))


# Headers


def test_an_unknown_kind_is_refused() -> None:
    with pytest.raises(ProtocolError, match="kind"):
        parse_pipe_header(_header(99, 0))


def test_a_huge_announced_length_is_refused_before_any_body_is_read() -> None:
    with pytest.raises(ProtocolError):
        parse_pipe_header(_header(PipeKind.AUDIO, 2**32 - 2))


# Reading, on both sides of the pipe


async def test_frames_round_trip_through_the_daemons_reader() -> None:
    reader = _reader(b"".join(encode_pipe_frame(kind, body) for kind, body in _FRAMES))

    assert [await read_pipe_frame(reader) for _ in _FRAMES] == _FRAMES


def test_frames_round_trip_through_the_workers_reader() -> None:
    source = io.BytesIO(b"".join(encode_pipe_frame(kind, body) for kind, body in _FRAMES))

    assert [read_pipe_frame_from(source) for _ in _FRAMES] == _FRAMES
    assert read_pipe_frame_from(source) is None


@pytest.mark.parametrize(
    "data",
    [b"", b"\x03\x00", encode_pipe_frame(PipeKind.AUDIO, b"\x01\x00\x02\x00")[:-1]],
)
async def test_the_daemon_treats_a_stream_ending_early_as_an_error(data: bytes) -> None:
    with pytest.raises(ProtocolError):
        await read_pipe_frame(_reader(data))


@pytest.mark.parametrize("data", [b"\x02\x00", encode_pipe_frame(PipeKind.SPEAK, b"hello")[:-1]])
def test_the_worker_treats_a_cut_short_frame_as_an_error(data: bytes) -> None:
    with pytest.raises(ProtocolError):
        read_pipe_frame_from(io.BytesIO(data))


async def test_the_daemon_refuses_an_oversized_frame_from_the_worker() -> None:
    with pytest.raises(ProtocolError):
        await read_pipe_frame(_reader(_header(PipeKind.AUDIO, MAX_AUDIO_FRAME_BYTES + 2)))


class _Trickle(io.RawIOBase):
    """A pipe that delivers one byte per read, as a slow writer can."""

    def __init__(self, data: bytes) -> None:
        self._data = data

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        chunk, self._data = self._data[:1], self._data[1:]
        return chunk


def test_the_worker_reassembles_a_frame_delivered_byte_by_byte() -> None:
    frame = encode_pipe_frame(PipeKind.SPEAK, b"slowly")

    assert read_pipe_frame_from(_Trickle(frame)) == (PipeKind.SPEAK, b"slowly")
