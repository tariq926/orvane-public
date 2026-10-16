"""Framing between the daemon and the text to speech worker process (ADR 0013).

The worker runs Piper, which is GPL-licensed, in its own process; the daemon only exchanges
these frames with it over the worker's stdin and stdout. A frame is a kind byte and a 4-byte
big-endian body length, then the body:

- `READY` (worker to daemon, empty): the voice loaded; sent once, first.
- `SPEAK` (daemon to worker): one sentence as UTF-8.
- `AUDIO` (worker to daemon): whole samples of the sentence in the wire PCM format.
- `END` (worker to daemon, empty): the sentence is complete.
- `FAILED` (worker to daemon, empty): this sentence could not be spoken; the worker carries on.
  It carries no message, so nothing about the text leaves the worker.

Limits are checked from the header, before a body is read.
"""

from __future__ import annotations

import asyncio
import struct
from enum import IntEnum
from typing import BinaryIO, Final

from orvane.voice.errors import ProtocolError
from orvane.voice.protocol import BYTES_PER_SECOND, SAMPLE_BYTES
from orvane.voice.sentences import MAX_SPOKEN_CHARS

PIPE_HEADER_BYTES: Final = 5
MAX_SENTENCE_BYTES: Final = 4 * MAX_SPOKEN_CHARS
"""A sentence is at most `MAX_SPOKEN_CHARS` characters of at most 4 UTF-8 bytes each."""
MAX_AUDIO_FRAME_BYTES: Final = BYTES_PER_SECOND
_HEADER: Final = struct.Struct(">BI")


class PipeKind(IntEnum):
    """What a pipe frame carries."""

    READY = 1
    SPEAK = 2
    AUDIO = 3
    END = 4
    FAILED = 5


_LIMITS: Final[dict[PipeKind, int]] = {
    PipeKind.READY: 0,
    PipeKind.SPEAK: MAX_SENTENCE_BYTES,
    PipeKind.AUDIO: MAX_AUDIO_FRAME_BYTES,
    PipeKind.END: 0,
    PipeKind.FAILED: 0,
}
_KINDS: Final = {kind.value: kind for kind in PipeKind}


def encode_pipe_frame(kind: PipeKind, body: bytes = b"") -> bytes:
    """Return `body` framed as `kind`.

    Raises:
        ProtocolError: The body is too large for its kind, or audio is not whole samples.
    """
    _check(kind, len(body))
    return _HEADER.pack(kind.value, len(body)) + body


def parse_pipe_header(header: bytes) -> tuple[PipeKind, int]:
    """Return the kind and body length a header announces.

    Raises:
        ProtocolError: Unknown kind, or a length its kind does not allow.
    """
    raw_kind, length = _HEADER.unpack(header)
    kind = _KINDS.get(raw_kind)
    if kind is None:
        raise ProtocolError("unknown text to speech frame kind")
    _check(kind, length)
    return kind, length


async def read_pipe_frame(reader: asyncio.StreamReader) -> tuple[PipeKind, bytes]:
    """Read one frame from the worker.

    Raises:
        ProtocolError: The frame is malformed, or the stream ended inside or before it.
    """
    header: bytes | None = None
    body: bytes | None = None
    try:
        header = await reader.readexactly(PIPE_HEADER_BYTES)
        kind, length = parse_pipe_header(header)
        body = await reader.readexactly(length)
    except asyncio.IncompleteReadError:
        pass
    if header is None or body is None:
        raise ProtocolError("the text to speech worker stopped mid-stream")
    return kind, body


def read_pipe_frame_from(source: BinaryIO) -> tuple[PipeKind, bytes] | None:
    """Read one frame from a blocking stream, for the worker; None at a clean end of input.

    Raises:
        ProtocolError: The frame is malformed or cut short.
    """
    header = _read_exactly(source, PIPE_HEADER_BYTES)
    if not header:
        return None
    if len(header) < PIPE_HEADER_BYTES:
        raise ProtocolError("text to speech frame header was cut short")
    kind, length = parse_pipe_header(header)
    body = _read_exactly(source, length)
    if len(body) < length:
        raise ProtocolError("text to speech frame body was cut short")
    return kind, body


def _read_exactly(source: BinaryIO, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = source.read(count - len(data))
        if not chunk:
            break
        data += chunk
    return data


def _check(kind: PipeKind, length: int) -> None:
    if length > _LIMITS[kind]:
        raise ProtocolError("text to speech frame is too large for its kind")
    if kind is PipeKind.AUDIO and (length == 0 or length % SAMPLE_BYTES):
        raise ProtocolError("text to speech audio must be whole samples")
