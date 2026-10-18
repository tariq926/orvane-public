"""The egress gate: the one way Orvane talks to the network (U14, ADR 0028).

A caller names a `Purpose`; each purpose has a fixed `Route`, in code and never in configuration,
that says how far a request may reach, by which schemes, and the most sensitive data it may carry.
The gate wraps the real transport, so every request is checked before a byte is sent, and so is
every redirect hop, since the client asks the transport once per hop:

- loopback routes take only loopback IP literals, so no DNS answer can redirect them;
- internet routes take only global addresses, whether written as a literal or resolved from a
  name, and check the connected peer again afterwards, against DNS rebinding;
- an internet request's decoded URL and body are classified, and the higher of the declared
  and the found class must not exceed the route's.

Clients never read proxy settings from the environment, which would route around the gate. A
refusal names its reason, never the URL or the body, and is logged without the host.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final, NoReturn, Protocol, final
from urllib.parse import unquote_plus

import httpx

from orvane.common.log import get_logger
from orvane.glassbox.classifiers.outgoing import classify_outgoing, most_sensitive, rank
from orvane.glassbox.errors import GlassBoxError
from orvane.kernel.data_classes import DataClass

_log = get_logger(__name__)

DEFAULT_TIMEOUT: Final = httpx.Timeout(10.0)
DEFAULT_MAX_REDIRECTS: Final = 5
MAX_CLASSIFIED_BODY_BYTES: Final = 1 << 20
"""Largest request body classified before an internet request; larger ones are refused."""

Resolver = Callable[[str], Sequence[str]]
"""Return every address a host name resolves to; raises `OSError` when it resolves to none."""


class Purpose(StrEnum):
    """Why Orvane is making a request; each has one fixed route."""

    LOCAL_MODEL = "local_model"
    """The model runtime (Ollama) on this computer."""
    DAEMON_API = "daemon_api"
    """The CLI talking to the Orvane daemon."""
    MODEL_DOWNLOAD = "model_download"
    """Model files pinned by SHA-256 in the model manifest."""
    WEB_FETCH = "web_fetch"
    """A web page the user asked Orvane to read (4.3)."""
    WEB_BROWSE = "web_browse"
    """Requests a read-only browser makes while rendering a page the user asked for (4.5)."""
    WEB_SEARCH = "web_search"
    CLOUD_PUBLIC = "cloud_public"
    """The user's own cloud model, carrying Public data only (Cloud Router, 4.7)."""
    CLOUD_PERSONAL = "cloud_personal"
    """The user's own cloud model, allowed Personal data because the user chose so (4.7)."""
    """The local search service (SearXNG), which forwards each query to search engines (4.4)."""


class Reach(StrEnum):
    """How far a route may go."""

    LOOPBACK = "loopback"
    INTERNET = "internet"


@dataclass(frozen=True, slots=True)
class Route:
    """Where a purpose may send requests and the most sensitive data they may carry."""

    reach: Reach
    schemes: frozenset[str]
    highest: DataClass
    forwards: bool = False
    """Whether a loopback destination passes requests on to the internet, so what they carry
    is classified as for an internet route."""


ROUTES: Final = MappingProxyType(
    {
        Purpose.LOCAL_MODEL: Route(Reach.LOOPBACK, frozenset({"http"}), DataClass.SENSITIVE),
        Purpose.DAEMON_API: Route(Reach.LOOPBACK, frozenset({"http"}), DataClass.SENSITIVE),
        Purpose.MODEL_DOWNLOAD: Route(Reach.INTERNET, frozenset({"https"}), DataClass.PUBLIC),
        Purpose.WEB_FETCH: Route(Reach.INTERNET, frozenset({"https"}), DataClass.PUBLIC),
        Purpose.WEB_BROWSE: Route(Reach.INTERNET, frozenset({"https"}), DataClass.PUBLIC),
        Purpose.CLOUD_PUBLIC: Route(Reach.INTERNET, frozenset({"https"}), DataClass.PUBLIC),
        Purpose.CLOUD_PERSONAL: Route(Reach.INTERNET, frozenset({"https"}), DataClass.PERSONAL),
        Purpose.WEB_SEARCH: Route(
            Reach.LOOPBACK, frozenset({"http"}), DataClass.PUBLIC, forwards=True
        ),
    }
)


class DenialReason(StrEnum):
    """Why the gate refused a request."""

    SCHEME = "scheme"
    HOSTNAME_NOT_ALLOWED = "hostname_not_allowed"
    NOT_LOOPBACK = "not_loopback"
    NOT_PUBLIC_ADDRESS = "not_public_address"
    UNRESOLVED = "unresolved"
    DATA_CLASS = "data_class"
    PEER_NOT_PUBLIC = "peer_not_public"
    METHOD = "method"
    """A read-only client tried to write (a browser page posting a form)."""
    BODY_UNREADABLE = "body_unreadable"
    """The body is streamed, or larger than `MAX_CLASSIFIED_BODY_BYTES`, so it cannot be checked."""


class EgressDeniedError(GlassBoxError):
    """The egress gate refused a request. It names the purpose and reason, never the URL.

    Attributes:
        purpose: What the request was for.
        reason: Why it was refused.
    """

    def __init__(self, purpose: Purpose, reason: DenialReason) -> None:
        """Record the refusal."""
        super().__init__(f"the egress gate refused a {purpose} request: {reason}")
        self.purpose = purpose
        self.reason = reason


@dataclass(frozen=True, slots=True)
class EgressRecord:
    """One request the gate decided on, for the Ledger (the Privacy Dashboard's record).

    Attributes:
        purpose: What it was for.
        reach: How far it went.
        host: Where it went; personal, so it is stored only encrypted.
        allowed: Whether the gate let it out.
        reason: Why not, when refused.
    """

    purpose: Purpose
    reach: Reach
    host: str
    allowed: bool
    reason: DenialReason | None = None


class EgressRecorder(Protocol):
    """Keeps a record of each request an async client's gate decided on."""

    async def record(self, entry: EgressRecord) -> None:
        """Record `entry`. Raising stops the request: nothing leaves unrecorded."""
        ...


def system_resolver(host: str) -> Sequence[str]:
    """Resolve `host` through the system resolver.

    Raises:
        OSError: It does not resolve.
    """
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]


@final
@dataclass(frozen=True, slots=True)
class _Gate:
    """The checks for one purpose; shared by the sync and async transports."""

    purpose: Purpose
    route: Route
    declared: DataClass
    resolver: Resolver

    def literal_or_refuse(self, request: httpx.Request) -> str | None:
        """Check the scheme, data and any literal address; return a host name still to resolve.

        Raises:
            EgressDeniedError: Anything about the request is refused.
        """
        url = request.url
        if url.scheme not in self.route.schemes:
            self._refuse(DenialReason.SCHEME)
        address = _address(url.host)
        if self.route.reach is Reach.LOOPBACK:
            if address is None:
                self._refuse(DenialReason.HOSTNAME_NOT_ALLOWED)
            if not address.is_loopback:
                self._refuse(DenialReason.NOT_LOOPBACK)
            if self.route.forwards:
                self._check_data(request)
            return None
        self._check_data(request)
        if address is None:
            return url.host
        if not _public(address):
            self._refuse(DenialReason.NOT_PUBLIC_ADDRESS)
        return None

    def resolved(self, addresses: Sequence[str]) -> None:
        """Require every address a name resolved to be public.

        Raises:
            EgressDeniedError: It resolved to nothing, or to any non-public address.
        """
        parsed = [_address(address) for address in addresses]
        if not parsed:
            self._refuse(DenialReason.UNRESOLVED)
        if any(address is None or not _public(address) for address in parsed):
            self._refuse(DenialReason.NOT_PUBLIC_ADDRESS)

    def connected(self, response: httpx.Response) -> None:
        """Require the connected peer of an internet response to be public.

        Raises:
            EgressDeniedError: The peer is not a public address.
        """
        if self.route.reach is not Reach.INTERNET:
            return
        stream = response.extensions.get("network_stream")
        if stream is None:
            return
        peer = stream.get_extra_info("server_addr")
        host = peer[0] if isinstance(peer, tuple) and peer else None
        address = _address(host) if isinstance(host, str) else None
        if address is None or not _public(address):
            response.close()
            self._refuse(DenialReason.PEER_NOT_PUBLIC)

    def unresolved(self) -> NoReturn:
        """Refuse a name that resolved to nothing.

        Raises:
            EgressDeniedError: Always.
        """
        self._refuse(DenialReason.UNRESOLVED)

    def _check_data(self, request: httpx.Request) -> None:
        body = _body(request)
        if body is None or len(body) > MAX_CLASSIFIED_BODY_BYTES:
            self._refuse(DenialReason.BODY_UNREADABLE)
        found = most_sensitive(
            # A query string encodes spaces as `+`, so decode it as a form would.
            classify_outgoing(unquote_plus(str(request.url))),
            classify_outgoing(body.decode("utf-8", errors="replace")),
        )
        if rank(most_sensitive(found, self.declared)) > rank(self.route.highest):
            self._refuse(DenialReason.DATA_CLASS)

    def _refuse(self, reason: DenialReason) -> NoReturn:
        _log.warning("egress.denied", purpose=self.purpose.value, reason=reason.value)
        raise EgressDeniedError(self.purpose, reason)


@final
class _GatedTransport(httpx.BaseTransport):
    """Checks each request, and its connected peer, around the real transport."""

    def __init__(self, inner: httpx.BaseTransport, gate: _Gate) -> None:
        self._inner = inner
        self._gate = gate

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        host = self._gate.literal_or_refuse(request)
        if host is not None:
            try:
                addresses = self._gate.resolver(host)
            except OSError:
                addresses = None
            if addresses is None:
                self._gate.unresolved()
            else:
                self._gate.resolved(addresses)
        response = self._inner.handle_request(request)
        self._gate.connected(response)
        return response

    def close(self) -> None:
        self._inner.close()


@final
class _GatedAsyncTransport(httpx.AsyncBaseTransport):
    """The async twin of `_GatedTransport`; resolution runs off the event loop."""

    def __init__(
        self, inner: httpx.AsyncBaseTransport, gate: _Gate, recorder: EgressRecorder | None
    ) -> None:
        self._inner = inner
        self._gate = gate
        self._recorder = recorder

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            response = await self._checked(request)
        except EgressDeniedError as refusal:
            await self._record(request, refusal.reason)
            raise
        return response

    async def _checked(self, request: httpx.Request) -> httpx.Response:
        await _admitted(self._gate, request)
        await self._record(request, None)
        response = await self._inner.handle_async_request(request)
        if response.extensions.get("network_stream") is not None:
            try:
                self._gate.connected(response)
            except EgressDeniedError:
                await response.aclose()
                raise
        return response

    async def _record(self, request: httpx.Request, refused: DenialReason | None) -> None:
        await _record(self._recorder, self._gate, request, refused)

    async def aclose(self) -> None:
        await self._inner.aclose()


async def _admitted(gate: _Gate, request: httpx.Request) -> None:
    """Every check before sending: scheme, data, and the address, resolved off the event loop.

    Raises:
        EgressDeniedError: The request is refused.
    """
    host = gate.literal_or_refuse(request)
    if host is None:
        return
    try:
        addresses: Sequence[str] | None = await asyncio.to_thread(gate.resolver, host)
    except OSError:
        addresses = None
    if addresses is None:
        gate.unresolved()
    gate.resolved(addresses)


async def _record(
    recorder: EgressRecorder | None,
    gate: _Gate,
    request: httpx.Request,
    refused: DenialReason | None,
) -> None:
    if recorder is None:
        return
    await recorder.record(
        EgressRecord(
            gate.purpose,
            gate.route.reach,
            request.url.host,
            allowed=refused is None,
            reason=refused,
        )
    )


async def admit(
    purpose: Purpose,
    url: str,
    *,
    method: str = "GET",
    resolver: Resolver | None = None,
    recorder: EgressRecorder | None = None,
) -> None:
    """Check one request a client makes itself (a browser), exactly as the transports would.

    For clients whose network Orvane does not own: they ask before each request and abort it
    if refused. The decision is recorded either way.

    Raises:
        EgressDeniedError: The request is refused.
    """
    gate = _gate(purpose, resolver, DataClass.PUBLIC)
    request = httpx.Request(method, url)
    try:
        await _admitted(gate, request)
    except EgressDeniedError as refusal:
        await _record(recorder, gate, request, refusal.reason)
        raise
    await _record(recorder, gate, request, None)


def _gate(purpose: Purpose, resolver: Resolver | None, data_class: DataClass) -> _Gate:
    return _Gate(purpose, ROUTES[purpose], data_class, resolver or system_resolver)


def client(  # noqa: PLR0913 - a client's options, each with a safe default
    purpose: Purpose,
    *,
    base_url: str = "",
    timeout: httpx.Timeout = DEFAULT_TIMEOUT,
    transport: httpx.BaseTransport | None = None,
    resolver: Resolver | None = None,
    data_class: DataClass = DataClass.PUBLIC,
    follow_redirects: bool = False,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
) -> httpx.Client:
    """Return a synchronous client whose every request passes the gate for `purpose`.

    Args:
        purpose: What the requests are for; it fixes their route.
        base_url: Prefixed to relative request URLs.
        timeout: Connect, read, write and pool timeouts.
        transport: Replaces the network, in tests; it is gated all the same.
        resolver: Resolves host names for internet routes; the system resolver by default.
        data_class: The most sensitive data the caller knows its requests carry.
        follow_redirects: Whether to follow redirects; each hop is checked again.
        max_redirects: How many hops at most.
    """
    inner = transport or httpx.HTTPTransport(trust_env=False)
    return httpx.Client(
        base_url=base_url,
        timeout=timeout,
        transport=_GatedTransport(inner, _gate(purpose, resolver, data_class)),
        trust_env=False,
        follow_redirects=follow_redirects,
        max_redirects=max_redirects,
    )


def async_client(  # noqa: PLR0913 - a client's options, each with a safe default
    purpose: Purpose,
    *,
    base_url: str = "",
    timeout: httpx.Timeout = DEFAULT_TIMEOUT,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Resolver | None = None,
    data_class: DataClass = DataClass.PUBLIC,
    follow_redirects: bool = False,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    recorder: EgressRecorder | None = None,
) -> httpx.AsyncClient:
    """Return an async client whose every request passes the gate for `purpose`.

    Takes the same arguments as `client`, and `recorder`, which records each request the gate
    allowed or refused (the daemon's Ledger).
    """
    return httpx.AsyncClient(
        base_url=base_url,
        timeout=timeout,
        transport=async_network(
            purpose,
            transport=transport,
            resolver=resolver,
            data_class=data_class,
            recorder=recorder,
        ),
        trust_env=False,
        follow_redirects=follow_redirects,
        max_redirects=max_redirects,
    )


def async_network(
    purpose: Purpose,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Resolver | None = None,
    data_class: DataClass = DataClass.PUBLIC,
    recorder: EgressRecorder | None = None,
) -> httpx.AsyncBaseTransport:
    """Return the gated network transport for `purpose`, for clients that wrap their own."""
    inner = transport or httpx.AsyncHTTPTransport(trust_env=False)
    return _GatedAsyncTransport(inner, _gate(purpose, resolver, data_class), recorder)


def _body(request: httpx.Request) -> bytes | None:
    """The request body if it can be known before sending, else None (a real stream).

    A redirect hop is rebuilt around its original body without reading it; that body is an
    in-memory `ByteStream`, which can be iterated again without consuming anything.
    """
    try:
        return request.content
    except httpx.RequestNotRead:
        pass
    if isinstance(request.stream, httpx.ByteStream):
        return b"".join(request.stream)
    return None


def _address(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Return `host` as an IP address (IPv4-mapped IPv6 as IPv4), or None for a name."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether `address` is on the public internet: not this computer or any private network."""
    return address.is_global and not (
        address.is_multicast
        or address.is_loopback
        or address.is_link_local
        or address.is_private
        or address.is_reserved
        or address.is_unspecified
    )
