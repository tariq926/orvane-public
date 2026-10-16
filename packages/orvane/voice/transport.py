"""The voice socket: frames over a private Unix socket between the audio process and daemon.

The audio process connects to `<runtime dir>/voice.sock`. A Unix socket rather than a loopback
port, because loopback keeps out other machines but not other local users
(`orvane.common.listeners`); this socket is reachable only by its owner:

- its directory must be a real directory (not a symlink) owned by this user with no group or
  other permissions, and is created that way;
- the socket itself is mode 0600;
- every connecting process's user id is read from the kernel (`SO_PEERCRED`) and must match.

One audio process is served at a time; a second connection is closed. A socket file left by a
crash is replaced, but a socket another live daemon is serving, or any other file, is never
touched. Linux only, like the rest of the platform layer.
"""

from __future__ import annotations

import asyncio
import os
import socket
import stat
import struct
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Final, final

from orvane.common.log import get_logger
from orvane.voice.errors import (
    ConnectionClosedError,
    PeerNotTrustedError,
    ProtocolError,
    TransportError,
    VoiceError,
    VoiceUnavailableError,
)
from orvane.voice.protocol import HEADER_BYTES, FrameHeader, read_frame_header

SOCKET_NAME: Final = "voice.sock"
RUNTIME_DIR_VARIABLE: Final = "XDG_RUNTIME_DIR"
VOICE_DIRECTORY_NAME: Final = "orvane"
_MAX_UNIX_PATH_BYTES: Final = 107
_PRIVATE_DIRECTORY: Final = 0o700
_PRIVATE_SOCKET: Final = 0o600
_UCRED: Final = struct.Struct("3i")
"""`struct ucred`: pid, uid, gid."""

_log = get_logger(__name__)

ConnectionHandler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]
"""Serves one connected audio process; returning or raising `VoiceError` ends the connection."""


async def read_frame(reader: asyncio.StreamReader) -> tuple[FrameHeader, bytes]:
    """Read one whole frame, refusing a bad header before reading its body.

    Args:
        reader: The connection to read from.

    Returns:
        The parsed header and exactly `header.length` body bytes.

    Raises:
        ConnectionClosedError: The peer closed the connection between frames, or it broke.
        ProtocolError: The header is invalid, or the connection closed mid-frame.
    """
    raw, complete = await _read_exactly(reader, HEADER_BYTES)
    if not complete:
        if not raw:
            raise ConnectionClosedError("the peer closed the voice connection")
        raise ProtocolError("voice frame header was cut short")
    header = read_frame_header(raw)
    body, complete = await _read_exactly(reader, header.length)
    if not complete:
        raise ProtocolError("voice frame body was cut short")
    return header, body


async def write_frame(writer: asyncio.StreamWriter, frame: bytes) -> None:
    """Send one encoded frame, waiting while the peer's buffer is full.

    Args:
        writer: The connection to write to.
        frame: A frame from `orvane.voice.protocol.encode_frame`.

    Raises:
        ConnectionClosedError: The connection broke.
    """
    broken = False
    try:
        writer.write(frame)
        await writer.drain()
    except ConnectionError:
        broken = True
    if broken:
        raise ConnectionClosedError("the voice connection broke")


def peer_uid(sock: socket.socket) -> int:
    """Return the user id of the process at the other end of a Unix socket, from the kernel.

    Args:
        sock: A connected Unix stream socket.

    Returns:
        The peer's user id as the kernel recorded it when the connection was made.
    """
    credentials = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size)
    _pid, uid, _gid = _UCRED.unpack(credentials)
    return int(uid)


def voice_directory(environ: Mapping[str, str]) -> Path:
    """Return the private directory for the voice socket; both peers find it here.

    Only the per-user runtime directory is used: it is owned by the user, cleared at logout
    and never shared. There is deliberately no fallback to `/tmp`.

    Raises:
        VoiceUnavailableError: `XDG_RUNTIME_DIR` is unset, empty or not absolute.
    """
    runtime = environ.get(RUNTIME_DIR_VARIABLE, "")
    if not runtime or not Path(runtime).is_absolute():
        raise VoiceUnavailableError("XDG_RUNTIME_DIR is not an absolute path")
    return Path(runtime) / VOICE_DIRECTORY_NAME


async def connect_to_daemon(
    directory: Path,
    *,
    peer_uid_of: Callable[[socket.socket], int] = peer_uid,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Connect the audio process to the daemon's voice socket in `directory`.

    Microphone audio flows over this connection, so the serving process must be this user's,
    read from the kernel like the server's own check on its peers.

    Args:
        directory: The voice directory, from `voice_directory`.
        peer_uid_of: Reads the server's user id; replaced in tests.

    Raises:
        TransportError: Nothing is serving the socket (yet).
        PeerNotTrustedError: Another user's process is serving it.
    """
    reader: asyncio.StreamReader | None = None
    writer: asyncio.StreamWriter | None = None
    with suppress(OSError):
        reader, writer = await asyncio.open_unix_connection(str(directory / SOCKET_NAME))
    if reader is None or writer is None:
        raise TransportError("the voice socket is not being served")
    if peer_uid_of(writer.get_extra_info("socket")) != os.geteuid():
        await close_connection(writer)
        raise PeerNotTrustedError("the voice socket is served by another user")
    return reader, writer


@final
class VoiceSocketServer:
    """Serves the audio process on a private Unix socket."""

    def __init__(
        self,
        directory: Path,
        handler: ConnectionHandler,
        *,
        peer_uid_of: Callable[[socket.socket], int] = peer_uid,
    ) -> None:
        """Prepare to serve; nothing touches the filesystem until `start`.

        Args:
            directory: The private directory to hold the socket, such as
                `$XDG_RUNTIME_DIR/orvane`; created if missing, but not its parents.
            handler: Serves each accepted audio process.
            peer_uid_of: Reads a connected peer's user id; replaced in tests.
        """
        self._directory = directory
        self._handler = handler
        self._peer_uid_of = peer_uid_of
        self._server: asyncio.Server | None = None
        self._active: asyncio.StreamWriter | None = None
        self._connections: dict[asyncio.StreamWriter, asyncio.Future[None]] = {}
        """Every open connection, and a future its handler completes once it is closed."""

    @property
    def path(self) -> Path:
        """The socket's path."""
        return self._directory / SOCKET_NAME

    async def start(self) -> None:
        """Make the directory safe, clear a stale socket, and start listening.

        Raises:
            TransportError: The path is too long, the directory is unsafe or cannot be created,
                another process is serving the socket, or a non-socket file is in the way.
        """
        await asyncio.to_thread(self._prepare)
        self._server = await asyncio.start_unix_server(self._connection, path=os.fspath(self.path))
        await asyncio.to_thread(os.chmod, self.path, _PRIVATE_SOCKET)

    async def stop(self) -> None:
        """Stop listening, close every connection, wait for its handler, remove the socket.

        Waiting matters: a connection accepted just before `stop` would otherwise still be
        open when the caller moves on, and its socket would leak.
        """
        server, self._server = self._server, None
        if server is None:
            return
        # A connection the kernel already handed to asyncio is wrapped in a transport by a task
        # scheduled for the next loop step. If the server closes first, CPython rejects that
        # transport half-built and leaks its socket, so let those tasks run before closing.
        await asyncio.sleep(0)
        server.close()
        finished = set(self._connections.values())
        for writer in self._connections:
            writer.close()
        if finished:
            await asyncio.wait(finished)
        await server.wait_closed()
        await asyncio.to_thread(self.path.unlink, missing_ok=True)

    def _prepare(self) -> None:
        """Blocking filesystem checks; run in a worker thread."""
        if len(os.fsencode(self.path)) > _MAX_UNIX_PATH_BYTES:
            raise TransportError("the voice socket path is too long for a Unix socket")
        _make_private_directory(self._directory)
        _clear_stale_socket(self.path)

    async def _connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        finished: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._connections[writer] = finished
        try:
            await self._serve_peer(reader, writer)
        finally:
            try:
                await close_connection(writer)
            finally:
                del self._connections[writer]
                finished.set_result(None)

    async def _serve_peer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._server is None:
            return
        if self._peer_uid_of(writer.get_extra_info("socket")) != os.geteuid():
            _log.warning("voice.peer_refused", reason="foreign_user")
            return
        if self._active is not None:
            _log.warning("voice.peer_refused", reason="already_connected")
            return
        self._active = writer
        _log.info("voice.peer_connected")
        try:
            await self._handler(reader, writer)
        except VoiceError as err:
            _log.warning("voice.peer_dropped", reason=type(err).__name__)
        finally:
            self._active = None


async def _read_exactly(reader: asyncio.StreamReader, size: int) -> tuple[bytes, bool]:
    """Return up to `size` bytes and whether all of them arrived before the stream ended."""
    try:
        data: bytes | None = await reader.readexactly(size)
    except asyncio.IncompleteReadError as err:
        return err.partial, False
    except ConnectionError:
        data = None
    if data is None:
        raise ConnectionClosedError("the voice connection broke")
    return data, True


async def close_connection(writer: asyncio.StreamWriter) -> None:
    """Close a voice connection, tolerating one the peer already broke."""
    writer.close()
    with suppress(ConnectionError):
        await writer.wait_closed()


def _make_private_directory(directory: Path) -> None:
    """Create `directory` as 0700, or require an existing one to be private and ours."""
    creatable = True
    try:
        directory.mkdir(mode=_PRIVATE_DIRECTORY)
    except FileExistsError:
        creatable = True
    except OSError:
        creatable = False
    if not creatable:
        raise TransportError("the voice socket directory cannot be created")
    info = os.lstat(directory)
    if not stat.S_ISDIR(info.st_mode):
        raise TransportError("the voice socket directory is not a real directory")
    if info.st_uid != os.geteuid():
        raise TransportError("the voice socket directory belongs to another user")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise TransportError("the voice socket directory is reachable by other users")


def _clear_stale_socket(path: Path) -> None:
    """Remove a socket left by a crashed daemon; refuse a live one or any other file."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(info.st_mode):
        raise TransportError("a file that is not a socket occupies the voice socket path")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        try:
            probe.connect(os.fspath(path))
        except ConnectionRefusedError:
            live = False
        else:
            live = True
    if live:
        raise TransportError("another process is already serving the voice socket")
    path.unlink()
