"""The egress gate: each request goes only where its purpose allows, with only what may leave."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence

import httpx
import pytest

from orvane.glassbox.egress_gate import (
    DenialReason,
    EgressDeniedError,
    EgressRecord,
    Purpose,
    admit,
    async_client,
    client,
)
from orvane.kernel.data_classes import DataClass

PUBLIC_IP = "93.184.215.14"


def _resolver(*addresses: str) -> Callable[[str], Sequence[str]]:
    def resolve(_host: str) -> Sequence[str]:
        return addresses

    return resolve


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text="ok", request=request)


def _denied(
    purpose: Purpose,
    url: str,
    *,
    resolver: Callable[[str], Sequence[str]] | None = None,
    data_class: DataClass = DataClass.PUBLIC,
) -> DenialReason:
    with (
        client(
            purpose,
            transport=httpx.MockTransport(_ok),
            resolver=resolver,
            data_class=data_class,
        ) as gated,
        pytest.raises(EgressDeniedError) as caught,
    ):
        gated.get(url)
    return caught.value.reason


# Routes


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434/api/tags", "http://[::1]:11434/"])
def test_the_local_model_is_reached_on_loopback(url: str) -> None:
    with client(Purpose.LOCAL_MODEL, transport=httpx.MockTransport(_ok)) as gated:
        assert gated.get(url).text == "ok"


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://localhost:11434/", DenialReason.HOSTNAME_NOT_ALLOWED),
        ("http://192.168.1.5:11434/", DenialReason.NOT_LOOPBACK),
        ("http://93.184.215.14/", DenialReason.NOT_LOOPBACK),
        ("ftp://127.0.0.1/", DenialReason.SCHEME),
    ],
)
def test_loopback_routes_take_only_loopback_literals(url: str, reason: DenialReason) -> None:
    assert _denied(Purpose.LOCAL_MODEL, url) is reason
    assert _denied(Purpose.DAEMON_API, url) is reason


def test_a_model_download_reaches_a_public_host_over_https() -> None:
    with client(
        Purpose.MODEL_DOWNLOAD,
        transport=httpx.MockTransport(_ok),
        resolver=_resolver(PUBLIC_IP),
    ) as gated:
        assert gated.get("https://huggingface.co/model.onnx").text == "ok"


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.20",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",  # noqa: S104 - an address that must be refused, not bound
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.5",
    ],
)
def test_internet_routes_never_reach_this_computer_or_a_private_network(address: str) -> None:
    literal = f"[{address}]" if ":" in address else address
    assert (
        _denied(Purpose.MODEL_DOWNLOAD, f"https://{literal}/x") is DenialReason.NOT_PUBLIC_ADDRESS
    )
    assert (
        _denied(Purpose.MODEL_DOWNLOAD, "https://rebind.example/x", resolver=_resolver(address))
        is DenialReason.NOT_PUBLIC_ADDRESS
    )


def test_a_name_with_any_private_address_is_refused() -> None:
    reason = _denied(
        Purpose.MODEL_DOWNLOAD,
        "https://mixed.example/x",
        resolver=_resolver(PUBLIC_IP, "127.0.0.1"),
    )

    assert reason is DenialReason.NOT_PUBLIC_ADDRESS


def test_a_name_that_does_not_resolve_is_refused() -> None:
    def broken(_host: str) -> Sequence[str]:
        raise OSError("no such host")

    assert (
        _denied(Purpose.MODEL_DOWNLOAD, "https://nowhere.example/x", resolver=broken)
        is DenialReason.UNRESOLVED
    )


def test_internet_routes_require_https() -> None:
    reason = _denied(
        Purpose.MODEL_DOWNLOAD, "http://huggingface.co/x", resolver=_resolver(PUBLIC_IP)
    )

    assert reason is DenialReason.SCHEME


def test_every_redirect_hop_is_checked_again() -> None:
    seen: list[str] = []

    def redirect(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://127.0.0.1:11434/api/pull"})

    with (
        client(
            Purpose.MODEL_DOWNLOAD,
            transport=httpx.MockTransport(redirect),
            resolver=_resolver(PUBLIC_IP),
            follow_redirects=True,
        ) as gated,
        pytest.raises(EgressDeniedError) as caught,
    ):
        gated.get("https://huggingface.co/x")

    assert caught.value.reason is DenialReason.SCHEME
    assert seen == ["https://huggingface.co/x"]


class _Stream:
    def __init__(self, peer: str) -> None:
        self.peer = peer

    def get_extra_info(self, info: str) -> object:
        return (self.peer, 443) if info == "server_addr" else None


def test_the_connected_peer_is_checked_against_rebinding() -> None:
    def rebound(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, text="secret", request=request, extensions={"network_stream": _Stream("127.0.0.1")}
        )

    with (
        client(
            Purpose.MODEL_DOWNLOAD,
            transport=httpx.MockTransport(rebound),
            resolver=_resolver(PUBLIC_IP),
        ) as gated,
        pytest.raises(EgressDeniedError) as caught,
    ):
        gated.get("https://huggingface.co/x")

    assert caught.value.reason is DenialReason.PEER_NOT_PUBLIC


# What leaves


@pytest.mark.parametrize(
    "url",
    [
        "https://huggingface.co/x?token=ghp_" + "a" * 36,
        "https://huggingface.co/x?to=someone%40example.com",
        "https://huggingface.co/x?call=%2B254712345678",
    ],
)
def test_secrets_and_personal_data_never_leave_in_a_url(url: str) -> None:
    reason = _denied(Purpose.MODEL_DOWNLOAD, url, resolver=_resolver(PUBLIC_IP))

    assert reason is DenialReason.DATA_CLASS


def test_a_body_carrying_personal_data_is_refused_on_an_internet_route() -> None:
    with (
        client(
            Purpose.MODEL_DOWNLOAD,
            transport=httpx.MockTransport(_ok),
            resolver=_resolver(PUBLIC_IP),
        ) as gated,
        pytest.raises(EgressDeniedError) as caught,
    ):
        gated.post("https://huggingface.co/x", content=b"reply to me@example.org")

    assert caught.value.reason is DenialReason.DATA_CLASS


def test_a_declared_class_above_the_route_is_refused() -> None:
    reason = _denied(
        Purpose.MODEL_DOWNLOAD,
        "https://huggingface.co/x",
        resolver=_resolver(PUBLIC_IP),
        data_class=DataClass.PERSONAL,
    )

    assert reason is DenialReason.DATA_CLASS


def test_a_streamed_body_is_refused_on_an_internet_route() -> None:
    def chunks() -> Iterator[bytes]:
        yield b"unseen"

    with (
        client(
            Purpose.MODEL_DOWNLOAD,
            transport=httpx.MockTransport(_ok),
            resolver=_resolver(PUBLIC_IP),
        ) as gated,
        pytest.raises(EgressDeniedError) as caught,
    ):
        gated.post("https://huggingface.co/x", content=chunks())

    assert caught.value.reason is DenialReason.BODY_UNREADABLE


def test_loopback_routes_may_carry_sensitive_data_since_it_stays_here() -> None:
    with client(Purpose.LOCAL_MODEL, transport=httpx.MockTransport(_ok)) as gated:
        response = gated.post("http://127.0.0.1:11434/api/chat", content=b"mail me@example.org")

    assert response.text == "ok"


# The clients


def test_clients_never_take_proxies_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:3128")

    with client(Purpose.LOCAL_MODEL) as gated:
        assert gated.trust_env is False


def test_a_refusal_never_quotes_the_url() -> None:
    private_url = "https://huggingface.co/private-thing?q=me%40example.com"
    with (
        client(
            Purpose.MODEL_DOWNLOAD,
            transport=httpx.MockTransport(_ok),
            resolver=_resolver(PUBLIC_IP),
        ) as gated,
        pytest.raises(EgressDeniedError) as caught,
    ):
        gated.get(private_url)

    text = str(caught.value) + repr(caught.value)
    assert "private-thing" not in text
    assert "example.com" not in text
    assert caught.value.__cause__ is None and caught.value.__context__ is None


async def test_the_async_client_is_gated_the_same_way() -> None:
    async def ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok", request=request)

    async with async_client(Purpose.LOCAL_MODEL, transport=httpx.MockTransport(ok)) as gated:
        assert (await gated.get("http://127.0.0.1:11434/")).text == "ok"
        with pytest.raises(EgressDeniedError) as caught:
            await gated.get("http://10.0.0.5:11434/")

    assert caught.value.reason is DenialReason.NOT_LOOPBACK


async def test_the_async_client_checks_resolved_addresses() -> None:
    async def ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="ok", request=request)

    async with async_client(
        Purpose.MODEL_DOWNLOAD,
        transport=httpx.MockTransport(ok),
        resolver=_resolver("10.1.2.3"),
    ) as gated:
        with pytest.raises(EgressDeniedError) as caught:
            await gated.get("https://huggingface.co/x")

    assert caught.value.reason is DenialReason.NOT_PUBLIC_ADDRESS


def test_a_redirect_between_public_hosts_is_followed_and_each_hop_checked() -> None:
    hops: list[str] = []

    class _Recording(httpx.BaseTransport):
        """Like a real transport, it does not read the request before it is checked."""

        def handle_request(self, request: httpx.Request) -> httpx.Response:
            hops.append(str(request.url))
            if request.url.host == "cdn.example":
                return httpx.Response(200, text="file", request=request)
            return httpx.Response(302, headers={"location": "https://cdn.example/x"})

    with client(
        Purpose.MODEL_DOWNLOAD,
        transport=_Recording(),
        resolver=_resolver(PUBLIC_IP),
        follow_redirects=True,
    ) as gated:
        assert gated.get("https://huggingface.co/x").text == "file"

    assert hops == ["https://huggingface.co/x", "https://cdn.example/x"]


def test_search_reaches_the_local_search_service() -> None:
    with client(Purpose.WEB_SEARCH, transport=httpx.MockTransport(_ok)) as gated:
        assert gated.get("http://127.0.0.1:8888/search?q=nairobi+weather").text == "ok"


def test_search_never_reaches_a_remote_service() -> None:
    assert (
        _denied(Purpose.WEB_SEARCH, "http://93.184.215.14/search?q=x") is DenialReason.NOT_LOOPBACK
    )


@pytest.mark.parametrize(
    "query", ["mail%20me%40example.org", "call+%2B254712345678", "token%3Dghp_" + "a" * 36]
)
def test_a_search_query_carrying_personal_data_never_leaves(query: str) -> None:
    # The search service forwards queries to the internet, so its route classifies them.
    reason = _denied(Purpose.WEB_SEARCH, f"http://127.0.0.1:8888/search?q={query}")

    assert reason is DenialReason.DATA_CLASS


async def test_admit_checks_a_url_for_a_client_that_makes_its_own_requests() -> None:
    await admit(Purpose.WEB_BROWSE, "https://news.example/app.js", resolver=_resolver(PUBLIC_IP))

    for url, reason in (
        ("http://news.example/", DenialReason.SCHEME),
        ("https://127.0.0.1:11434/api/tags", DenialReason.NOT_PUBLIC_ADDRESS),
        ("https://169.254.169.254/latest", DenialReason.NOT_PUBLIC_ADDRESS),
        ("https://news.example/?to=me%40x.org", DenialReason.DATA_CLASS),
    ):
        with pytest.raises(EgressDeniedError) as caught:
            await admit(Purpose.WEB_BROWSE, url, resolver=_resolver(PUBLIC_IP))
        assert caught.value.reason is reason


async def test_admit_refuses_a_name_that_resolves_privately() -> None:
    with pytest.raises(EgressDeniedError) as caught:
        await admit(Purpose.WEB_BROWSE, "https://rebind.example/", resolver=_resolver("10.0.0.7"))

    assert caught.value.reason is DenialReason.NOT_PUBLIC_ADDRESS


async def test_admit_records_what_it_decided() -> None:
    records: list[EgressRecord] = []

    class _Recorder:
        async def record(self, entry: EgressRecord) -> None:
            records.append(entry)

    await admit(
        Purpose.WEB_BROWSE,
        "https://news.example/",
        resolver=_resolver(PUBLIC_IP),
        recorder=_Recorder(),
    )
    with pytest.raises(EgressDeniedError):
        await admit(
            Purpose.WEB_BROWSE,
            "https://10.0.0.1/",
            resolver=_resolver(PUBLIC_IP),
            recorder=_Recorder(),
        )

    assert [(r.host, r.allowed) for r in records] == [("news.example", True), ("10.0.0.1", False)]


def _cloud_post(purpose: Purpose, body: bytes) -> DenialReason | None:
    with client(
        purpose, transport=httpx.MockTransport(_ok), resolver=_resolver(PUBLIC_IP)
    ) as gated:
        try:
            gated.post(
                "https://generativelanguage.googleapis.com/v1beta/models/m:generateContent",
                content=body,
            )
        except EgressDeniedError as refusal:
            return refusal.reason
    return None


def test_the_public_cloud_route_carries_public_data_only() -> None:
    assert _cloud_post(Purpose.CLOUD_PUBLIC, b'{"text": "what is the capital of Peru?"}') is None
    assert (
        _cloud_post(Purpose.CLOUD_PUBLIC, b'{"text": "mail me@example.org"}')
        is DenialReason.DATA_CLASS
    )


def test_the_personal_cloud_route_carries_personal_data_but_never_secrets() -> None:
    assert _cloud_post(Purpose.CLOUD_PERSONAL, b'{"text": "mail me@example.org"}') is None
    secret = b'{"text": "my token is ghp_' + b"a" * 36 + b'"}'
    assert _cloud_post(Purpose.CLOUD_PERSONAL, secret) is DenialReason.DATA_CLASS
