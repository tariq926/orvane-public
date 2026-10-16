"""The voice socket: framing over streams and a private, same-user Unix socket server."""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import stat
import tempfile
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

from orvane.voice.errors import (
    ConnectionClosedError,
    PeerNotTrustedError,
    ProtocolError,
    TransportError,
    VoiceUnavailableError,
)
from orvane.voice.protocol import (
    HEADER_BYTES,
    AudioChunk,
    BargeIn,
    FrameKind,
    decode_from_audio,
    encode_frame,
)
from orvane.voice.transport import (
    SOCKET_NAME,
    VOICE_DIRECTORY_NAME,
    VoiceSocketServer,
    connect_to_daemon,
    peer_uid,
    read_frame,
    voice_directory,
    write_frame,
)

_TIMEOUT_S = 5


@pytest.fixture
def runtime_dir() -> Iterator[Path]:
    """A short private directory: Unix socket paths are limited to 107 bytes."""
    parent = Path(tempfile.mkdtemp(prefix="ov-"))
    yield parent / "orvane"
    shutil.rmtree(parent)


@pytest.fixture
async def stream_pair() -> AsyncIterator[
    tuple[asyncio.StreamReader, asyncio.StreamWriter, asyncio.StreamWriter]
]:
    """A reader on one end of a socket pair and writers on both ends."""
    left, right = socket.socketpair()
    reader, left_writer = await asyncio.open_connection(sock=left)
    _, right_writer = await asyncio.open_connection(sock=right)
    yield reader, left_writer, right_writer
    for writer in (left_writer, right_writer):
        writer.close()


async def _echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Answer every valid frame with one of the same kind, until the peer closes."""
    while True:
        message = decode_from_audio(*await read_frame(reader))
        reply: AudioChunk | BargeIn = (
            AudioChunk(turn=0, pcm=message.pcm)
            if isinstance(message, AudioChunk)
            else BargeIn(turn=0)
        )
        await write_frame(writer, encode_frame(reply))


@pytest.fixture
def private_dir(runtime_dir: Path) -> Path:
    runtime_dir.mkdir(mode=0o700)
    return runtime_dir


@pytest.fixture
def stale_socket_dir(private_dir: Path) -> Path:
    """A private directory holding a socket file nobody is listening on, as after a crash."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
        stale.bind(os.fspath(private_dir / SOCKET_NAME))
    return private_dir


@pytest.fixture
def occupant(private_dir: Path) -> Path:
    """A regular file sitting where the socket should go."""
    path = private_dir / SOCKET_NAME
    path.write_text("not a socket")
    return path


@pytest.fixture(params=[0o750, 0o705, 0o777])
def exposed_dir(runtime_dir: Path, request: pytest.FixtureRequest) -> Path:
    """A directory that other users can reach."""
    runtime_dir.mkdir()
    runtime_dir.chmod(request.param)
    return runtime_dir


@pytest.fixture
def symlinked_dir(runtime_dir: Path) -> Path:
    target = runtime_dir.parent / "elsewhere"
    target.mkdir(mode=0o700)
    runtime_dir.symlink_to(target)
    return runtime_dir


async def _connect(server: VoiceSocketServer) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_unix_connection(os.fspath(server.path))


async def _is_closed_by_server(reader: asyncio.StreamReader) -> bool:
    return await asyncio.wait_for(reader.read(1), _TIMEOUT_S) == b""


# Framing over streams


async def test_frames_cross_a_stream_intact(
    stream_pair: tuple[asyncio.StreamReader, asyncio.StreamWriter, asyncio.StreamWriter],
) -> None:
    reader, _, peer = stream_pair
    sent: list[BargeIn | AudioChunk] = [BargeIn(turn=3), AudioChunk(turn=3, pcm=b"\x01\x00" * 320)]
    for message in sent:
        await write_frame(peer, encode_frame(message))

    received = [decode_from_audio(*await read_frame(reader)) for _ in sent]

    assert received == sent


async def test_a_clean_close_between_frames_is_reported_as_closed(
    stream_pair: tuple[asyncio.StreamReader, asyncio.StreamWriter, asyncio.StreamWriter],
) -> None:
    reader, _, peer = stream_pair
    peer.close()

    with pytest.raises(ConnectionClosedError):
        await read_frame(reader)


async def test_writing_to_a_peer_that_stopped_reading_is_reported_as_closed(
    stream_pair: tuple[asyncio.StreamReader, asyncio.StreamWriter, asyncio.StreamWriter],
) -> None:
    _, writer, peer = stream_pair
    peer.get_extra_info("socket").shutdown(socket.SHUT_RD)

    with pytest.raises(ConnectionClosedError):
        for _ in range(64):
            await write_frame(writer, encode_frame(AudioChunk(turn=1, pcm=bytes(32_000))))


async def test_reading_from_a_reset_connection_is_reported_as_closed(
    stream_pair: tuple[asyncio.StreamReader, asyncio.StreamWriter, asyncio.StreamWriter],
) -> None:
    reader, _, peer = stream_pair
    reader.set_exception(ConnectionResetError())

    with pytest.raises(ConnectionClosedError):
        await read_frame(reader)
    del peer


@pytest.mark.parametrize("cut", [2, HEADER_BYTES + 3])
async def test_a_frame_cut_short_is_a_protocol_error(
    stream_pair: tuple[asyncio.StreamReader, asyncio.StreamWriter, asyncio.StreamWriter],
    cut: int,
) -> None:
    reader, _, peer = stream_pair
    peer.write(encode_frame(BargeIn(turn=1))[:cut])
    peer.close()

    with pytest.raises(ProtocolError):
        await read_frame(reader)


async def test_an_oversized_frame_is_refused_without_reading_its_body(
    stream_pair: tuple[asyncio.StreamReader, asyncio.StreamWriter, asyncio.StreamWriter],
) -> None:
    reader, _, peer = stream_pair
    peer.write((2**31).to_bytes(4, "big") + bytes([FrameKind.AUDIO]))
    await peer.drain()

    with pytest.raises(ProtocolError):
        await asyncio.wait_for(read_frame(reader), _TIMEOUT_S)


# Server


async def test_the_server_creates_a_private_directory_and_socket(runtime_dir: Path) -> None:
    server = VoiceSocketServer(runtime_dir, _echo)
    await server.start()
    try:
        assert server.path == runtime_dir / SOCKET_NAME
        directory = await asyncio.to_thread(runtime_dir.stat)
        sock = await asyncio.to_thread(server.path.stat)
        assert stat.S_IMODE(directory.st_mode) == 0o700
        assert stat.S_IMODE(sock.st_mode) == 0o600
        assert stat.S_ISSOCK(sock.st_mode)
    finally:
        await server.stop()


async def test_a_same_user_peer_exchanges_frames(runtime_dir: Path) -> None:
    server = VoiceSocketServer(runtime_dir, _echo)
    await server.start()
    try:
        reader, writer = await _connect(server)
        await write_frame(writer, encode_frame(AudioChunk(turn=1, pcm=b"\x02\x00")))

        reply = decode_from_audio(*await asyncio.wait_for(read_frame(reader), _TIMEOUT_S))

        assert reply == AudioChunk(turn=0, pcm=b"\x02\x00")
        writer.close()
    finally:
        await server.stop()


async def test_a_peer_owned_by_another_user_is_refused(runtime_dir: Path) -> None:
    handled: list[bool] = []

    async def record(_reader: asyncio.StreamReader, _writer: asyncio.StreamWriter) -> None:
        handled.append(True)

    server = VoiceSocketServer(runtime_dir, record, peer_uid_of=lambda _sock: os.geteuid() + 1)
    await server.start()
    try:
        reader, writer = await _connect(server)

        assert await _is_closed_by_server(reader)
        assert handled == []
        writer.close()
    finally:
        await server.stop()


async def test_a_second_audio_process_is_refused_while_one_is_connected(runtime_dir: Path) -> None:
    server = VoiceSocketServer(runtime_dir, _echo)
    await server.start()
    try:
        first_reader, first_writer = await _connect(server)
        await write_frame(first_writer, encode_frame(BargeIn(turn=1)))
        await asyncio.wait_for(read_frame(first_reader), _TIMEOUT_S)

        second_reader, second_writer = await _connect(server)

        assert await _is_closed_by_server(second_reader)
        second_writer.close()
        first_writer.close()
    finally:
        await server.stop()


async def test_a_peer_speaking_garbage_is_dropped_and_the_next_one_is_served(
    runtime_dir: Path,
) -> None:
    server = VoiceSocketServer(runtime_dir, _echo)
    await server.start()
    try:
        bad_reader, bad_writer = await _connect(server)
        bad_writer.write(b"\xff" * HEADER_BYTES)
        await bad_writer.drain()
        assert await _is_closed_by_server(bad_reader)
        bad_writer.close()

        reader, writer = await _connect(server)
        await write_frame(writer, encode_frame(BargeIn(turn=2)))

        assert decode_from_audio(*await asyncio.wait_for(read_frame(reader), _TIMEOUT_S))
        writer.close()
    finally:
        await server.stop()


async def test_stop_disconnects_the_peer_and_removes_the_socket(runtime_dir: Path) -> None:
    server = VoiceSocketServer(runtime_dir, _echo)
    await server.start()
    reader, writer = await _connect(server)
    await write_frame(writer, encode_frame(BargeIn(turn=1)))
    await asyncio.wait_for(read_frame(reader), _TIMEOUT_S)

    await asyncio.wait_for(server.stop(), _TIMEOUT_S)

    assert await _is_closed_by_server(reader)
    assert not server.path.exists()
    writer.close()


async def test_a_stale_socket_left_by_a_crash_is_replaced(stale_socket_dir: Path) -> None:
    server = VoiceSocketServer(stale_socket_dir, _echo)

    await server.start()
    try:
        reader, writer = await _connect(server)
        await write_frame(writer, encode_frame(BargeIn(turn=1)))
        assert await asyncio.wait_for(read_frame(reader), _TIMEOUT_S)
        writer.close()
    finally:
        await server.stop()


async def test_a_socket_another_daemon_is_serving_is_not_taken_over(runtime_dir: Path) -> None:
    first = VoiceSocketServer(runtime_dir, _echo)
    await first.start()
    try:
        with pytest.raises(TransportError):
            await VoiceSocketServer(runtime_dir, _echo).start()
        assert first.path.exists()
    finally:
        await first.stop()


async def test_a_regular_file_at_the_socket_path_is_left_alone(occupant: Path) -> None:
    with pytest.raises(TransportError):
        await VoiceSocketServer(occupant.parent, _echo).start()

    assert await asyncio.to_thread(occupant.read_text) == "not a socket"


async def test_a_directory_others_can_reach_is_refused(exposed_dir: Path) -> None:
    with pytest.raises(TransportError):
        await VoiceSocketServer(exposed_dir, _echo).start()


async def test_a_symlinked_directory_is_refused(symlinked_dir: Path) -> None:
    with pytest.raises(TransportError):
        await VoiceSocketServer(symlinked_dir, _echo).start()


@pytest.mark.skipif(os.geteuid() == 0, reason="root owns the probe directory")
async def test_a_directory_owned_by_another_user_is_refused() -> None:
    with pytest.raises(TransportError):
        await VoiceSocketServer(Path("/"), _echo).start()


async def test_a_directory_whose_parent_is_missing_is_refused(runtime_dir: Path) -> None:
    with pytest.raises(TransportError):
        await VoiceSocketServer(runtime_dir / "missing" / "orvane", _echo).start()


async def test_a_path_too_long_for_a_unix_socket_is_refused(runtime_dir: Path) -> None:
    with pytest.raises(TransportError):
        await VoiceSocketServer(runtime_dir / ("d" * 120), _echo).start()


async def test_stopping_a_server_that_never_started_is_harmless(runtime_dir: Path) -> None:
    await VoiceSocketServer(runtime_dir, _echo).stop()


def test_the_kernel_reports_the_peer_as_this_user() -> None:
    left, right = socket.socketpair()
    with left, right:
        assert peer_uid(left) == os.geteuid()


async def test_the_audio_process_connects_to_its_own_users_daemon(runtime_dir: Path) -> None:
    server = VoiceSocketServer(runtime_dir, _echo)
    await server.start()
    try:
        reader, writer = await connect_to_daemon(runtime_dir)
        await write_frame(writer, encode_frame(AudioChunk(turn=1, pcm=b"\x02\x00")))

        reply = decode_from_audio(*await asyncio.wait_for(read_frame(reader), _TIMEOUT_S))

        assert reply == AudioChunk(turn=0, pcm=b"\x02\x00")
        writer.close()
    finally:
        await server.stop()


async def test_the_audio_process_refuses_a_daemon_run_by_another_user(runtime_dir: Path) -> None:
    server = VoiceSocketServer(runtime_dir, _echo)
    await server.start()
    try:
        with pytest.raises(PeerNotTrustedError):
            await connect_to_daemon(runtime_dir, peer_uid_of=lambda _sock: os.geteuid() + 1)
    finally:
        await server.stop()


async def test_connecting_when_no_daemon_serves_is_a_transport_error(runtime_dir: Path) -> None:
    with pytest.raises(TransportError, match="not being served"):
        await connect_to_daemon(runtime_dir)


@pytest.mark.parametrize("environ", [{}, {"XDG_RUNTIME_DIR": ""}, {"XDG_RUNTIME_DIR": "run/user"}])
def test_without_an_absolute_runtime_directory_voice_is_unavailable(
    environ: dict[str, str],
) -> None:
    with pytest.raises(VoiceUnavailableError):
        voice_directory(environ)


def test_the_voice_directory_is_private_to_orvane_under_the_runtime_directory() -> None:
    assert voice_directory({"XDG_RUNTIME_DIR": "/run/user/1000"}) == Path(
        "/run/user/1000", VOICE_DIRECTORY_NAME
    )
