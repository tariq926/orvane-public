"""Fetching a page: through the egress gate, bounded, readable types only, never quoting the URL."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import httpx
import pytest

from orvane.glassbox.egress_gate import EgressDeniedError, Purpose, async_client
from orvane.online.fetch import (
    MAX_PAGE_BYTES,
    FetchError,
    FetchFailure,
    fetch_page,
    page_from_html,
)
from orvane.online.passages import MAX_READ_CHARS

Handler = Callable[[httpx.Request], httpx.Response]


def _public(_host: str) -> Sequence[str]:
    return ["93.184.215.14"]


def _client(handler: Handler) -> httpx.AsyncClient:
    return async_client(
        Purpose.WEB_FETCH,
        transport=httpx.MockTransport(handler),
        resolver=_public,
        follow_redirects=True,
    )


def _page(html: str, content_type: str = "text/html; charset=utf-8") -> Handler:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": content_type}, text=html)

    return answer


async def test_a_page_is_read_as_untrusted_text_from_its_host() -> None:
    async with _client(_page("<h1>Rain today</h1><script>x()</script>")) as client:
        page = await fetch_page(client, "https://news.example/weather")

    assert page.host == "news.example"
    assert page.text.source == "web"
    assert page.text.text_for_quarantine() == "Rain today"
    assert "Rain today" not in repr(page)


async def test_the_host_is_where_redirects_ended() -> None:
    def moved(request: httpx.Request) -> httpx.Response:
        if request.url.host == "old.example":
            return httpx.Response(301, headers={"location": "https://new.example/a"})
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="moved here")

    async with _client(moved) as client:
        page = await fetch_page(client, "https://old.example/a")

    assert page.host == "new.example"


@pytest.mark.parametrize(
    ("respond", "failure"),
    [
        (lambda _r: httpx.Response(404), FetchFailure.ERROR_STATUS),
        (lambda _r: httpx.Response(503), FetchFailure.ERROR_STATUS),
        (
            lambda _r: httpx.Response(
                200, headers={"content-type": "application/pdf"}, content=b"%PDF"
            ),
            FetchFailure.NOT_A_PAGE,
        ),
        (
            lambda _r: httpx.Response(
                200, headers={"content-type": "text/html"}, text="<style>p{}</style>"
            ),
            FetchFailure.EMPTY,
        ),
    ],
)
async def test_what_cannot_be_read_says_why(respond: Handler, failure: FetchFailure) -> None:
    async with _client(respond) as client:
        with pytest.raises(FetchError) as caught:
            await fetch_page(client, "https://news.example/private-path")

    assert caught.value.failure is failure
    assert "private-path" not in str(caught.value)


async def test_an_unreachable_page_never_chains_the_url() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            "could not reach https://news.example/private-path", request=request
        )

    async with _client(down) as client:
        with pytest.raises(FetchError) as caught:
            await fetch_page(client, "https://news.example/private-path")

    assert caught.value.failure is FetchFailure.UNREACHABLE
    assert caught.value.__cause__ is None and caught.value.__context__ is None


async def test_only_the_first_bytes_of_a_huge_page_are_read() -> None:
    huge = "<p>" + "a" * (MAX_PAGE_BYTES * 2) + "</p>"

    async with _client(_page(huge)) as client:
        page = await fetch_page(client, "https://news.example/huge")

    assert page.read_bytes <= MAX_PAGE_BYTES


async def test_the_declared_charset_is_used() -> None:
    def latin(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/plain; charset=iso-8859-1"},
            content="café".encode("latin-1"),
        )

    async with _client(latin) as client:
        page = await fetch_page(client, "https://news.example/")

    assert page.read_bytes == 4
    assert page.text.text_for_quarantine() == "café"


async def test_the_gate_still_decides_where_it_may_go() -> None:
    async with _client(_page("<p>x</p>")) as client:
        with pytest.raises(EgressDeniedError):
            await fetch_page(client, "http://news.example/")
        with pytest.raises(EgressDeniedError):
            await fetch_page(client, "https://169.254.169.254/latest/meta-data")


async def test_a_long_page_is_cut_to_the_passages_about_the_question() -> None:
    filler = "".join(f"<p>Paragraph {n} about railways and trade routes.</p>" for n in range(300))
    html = f"<h1>Nairobi</h1>{filler}<p>The population of Nairobi was 4.4 million.</p>{filler}"

    async with _client(_page(html)) as client:
        page = await fetch_page(client, "https://wiki.example/Nairobi", focus="population?")

    text = page.text.text_for_quarantine()
    assert "4.4 million" in text
    assert len(text) <= MAX_READ_CHARS


async def test_a_page_built_by_scripts_needs_a_browser() -> None:
    shell = "<html><body><div id='root'></div><script src='/app.js'></script></body></html>"

    async with _client(_page(shell)) as client:
        with pytest.raises(FetchError) as caught:
            await fetch_page(client, "https://app.example/")

    assert caught.value.failure is FetchFailure.NEEDS_SCRIPT


async def test_a_short_page_without_scripts_is_simply_short() -> None:
    async with _client(_page("<h1>Example Domain</h1><p>For documentation.</p>")) as client:
        page = await fetch_page(client, "https://example.com/")

    assert page.text.text_for_quarantine() == "Example Domain\nFor documentation."
    assert not page.thin


async def test_a_thin_page_with_scripts_is_read_but_marked_thin() -> None:
    async with _client(_page("<h1>Loading</h1><script src='/app.js'></script>")) as client:
        page = await fetch_page(client, "https://app.example/")

    assert page.thin and page.text.text_for_quarantine() == "Loading"


def test_rendered_html_goes_through_the_same_pipeline() -> None:
    page = page_from_html("app.example", "<main><p>Built by a script.</p></main>", focus=None)

    assert page.host == "app.example"
    assert page.text.text_for_quarantine() == "Built by a script."
