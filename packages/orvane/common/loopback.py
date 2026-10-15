"""Minimal loopback-only HTTP server for the daemon API (U21)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Final, final

from orvane.common.errors import OrvaneError

MAX_BODY_BYTES: Final = 1_048_576
ALLOWED_HOSTS: Final = frozenset({ip_address("127.0.0.1"), ip_address("::1")})


class LoopbackError(OrvaneError):
    """The loopback server refused a bind or request."""


@dataclass(frozen=True, slots=True)
class Request:
    """One HTTP request."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True, slots=True)
class Response:
    """One HTTP response."""

    status: int
    body: bytes
    content_type: str = "application/json"

    @classmethod
    def json(cls, status: int, payload: object) -> Response:
        """Build a JSON response."""
        return cls(status, json.dumps(payload, allow_nan=False).encode(), "application/json")


Handler = Callable[[Request], Awaitable[Response]]


def _validate_bind_host(host: str) -> None:
    try:
        address = ip_address(host)
    except ValueError as err:
        raise LoopbackError("bind address must be a loopback IP") from err
    if address not in ALLOWED_HOSTS:
        raise LoopbackError("the daemon may bind only to loopback")


@final
class LoopbackServer:
    """Serves one handler on a loopback TCP address."""

    def __init__(self, host: str, port: int, handler: Handler) -> None:
        """Refuse non-loopback hosts."""
        _validate_bind_host(host)
        self._host = host
        self._port = port
        self._handler = handler
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        """Start listening on the configured loopback address."""
        self._server = await asyncio.start_server(self._connection, self._host, self._port)

    @property
    def port(self) -> int:
        """Return the bound TCP port (valid after `start`)."""
        if self._server is None or not self._server.sockets:
            raise LoopbackError("server not started")
        return int(self._server.sockets[0].getsockname()[1])

    async def stop(self) -> None:
        """Close the listener and wait for shutdown."""
        if self._server is None:
            return
        self._server.close()
        await self._server.wait_closed()
        self._server = None

    async def serve_forever(self) -> None:
        """Accept connections until cancelled."""
        if self._server is None:
            await self.start()
        if self._server is None:
            raise LoopbackError("server not started")
        async with self._server:
            await self._server.serve_forever()

    async def _connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request = await _read_request(reader)
            response = await self._handler(request)
            writer.write(_format_response(response))
            await writer.drain()
        finally:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()


async def _read_request(reader: asyncio.StreamReader) -> Request:
    header_lines: list[str] = []
    while True:
        line = (await reader.readline()).decode("latin-1", errors="replace").rstrip("\r\n")
        if not line:
            break
        header_lines.append(line)
    if not header_lines:
        return Request("GET", "/", {}, b"")
    method, path, _ = header_lines[0].split(" ", 2)
    headers: dict[str, str] = {}
    for line in header_lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    length = int(headers.get("content-length", "0"))
    if length > MAX_BODY_BYTES:
        raise LoopbackError("request body too large")
    body = await reader.readexactly(length) if length else b""
    return Request(method.upper(), path.split("?", 1)[0], headers, body)


def _format_response(response: Response) -> bytes:
    status_text = {200: "OK", 401: "Unauthorized", 404: "Not Found", 400: "Bad Request"}.get(
        response.status, "Error"
    )
    header = (
        f"HTTP/1.1 {response.status} {status_text}\r\n"
        f"Content-Type: {response.content_type}\r\n"
        f"Content-Length: {len(response.body)}\r\n"
        f"Connection: close\r\n\r\n"
    )
    return header.encode("latin-1") + response.body
