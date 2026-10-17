"""The reader falls back to the read-only browser for pages built by scripts (4.5)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field

import httpx
import pytest
from fakes.scripted_backend import SequencedBackend, sequenced_model_client

from orvane.cognition.backend import StreamChunk
from orvane.glassbox.egress_gate import Purpose, async_client
from orvane.glassbox.handles import HandleStore
from orvane.kernel.events import SessionId
from orvane.online.browser import RenderedPage, RenderError
from orvane.online.fetch import FetchError, FetchFailure
from orvane.online.reader import WebReader

SESSION = SessionId("ses_browser")
SHELL = "<html><body><div id='app'></div><script src='/app.js'></script></body></html>"
THIN = "<html><body><h1>Loading</h1><script src='/app.js'></script></body></html>"
RENDERED = "<main><p>" + "The forecast is rain all afternoon in Nairobi. " * 8 + "</p></main>"


def _public(_host: str) -> Sequence[str]:
    return ["93.184.215.14"]


@dataclass
class _Renderer:
    html: str | None
    rendered: list[str] = field(default_factory=list)
    closed: bool = False

    async def render(self, url: str) -> RenderedPage:
        self.rendered.append(url)
        if self.html is None:
            raise RenderError("could not render")
        return RenderedPage("app.example", self.html)

    async def aclose(self) -> None:
        self.closed = True


def _reader(html: str, renderer: _Renderer | None, model: SequencedBackend) -> WebReader:
    def serve(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html"}, text=html)

    client = async_client(Purpose.WEB_FETCH, transport=httpx.MockTransport(serve), resolver=_public)
    return WebReader(client, sequenced_model_client(model), renderer)


def _answer(text: str) -> tuple[StreamChunk, ...]:
    return (StreamChunk(json.dumps({"answered": True, "answer": text})),)


async def test_a_page_built_by_scripts_is_read_through_the_browser() -> None:
    renderer = _Renderer(RENDERED)
    model = SequencedBackend(_answer("Rain all afternoon."))

    await _reader(SHELL, renderer, model).read(
        {"url": "https://app.example/"}, store=HandleStore(), session=SESSION
    )

    assert renderer.rendered == ["https://app.example/"]
    assert "rain all afternoon" in json.dumps(model.bodies)


async def test_without_a_browser_a_script_page_says_it_needs_one() -> None:
    with pytest.raises(FetchError) as caught:
        await _reader(SHELL, None, SequencedBackend()).read(
            {"url": "https://app.example/"}, store=HandleStore(), session=SESSION
        )

    assert caught.value.failure is FetchFailure.NEEDS_SCRIPT


async def test_a_thin_page_uses_the_browser_only_if_it_shows_more() -> None:
    model = SequencedBackend(_answer("a"), _answer("b"))
    fuller = _Renderer(RENDERED)
    emptier = _Renderer("<p>Hi</p>")

    await _reader(THIN, fuller, model).read(
        {"url": "https://app.example/"}, store=HandleStore(), session=SESSION
    )
    await _reader(THIN, emptier, model).read(
        {"url": "https://app.example/"}, store=HandleStore(), session=SESSION
    )

    first, second = (json.dumps(body) for body in model.bodies)
    assert "forecast is rain" in first
    assert "Loading" in second and "Hi" not in second


async def test_a_browser_that_fails_leaves_the_fetch_failure_standing() -> None:
    with pytest.raises(FetchError) as caught:
        await _reader(SHELL, _Renderer(None), SequencedBackend()).read(
            {"url": "https://app.example/"}, store=HandleStore(), session=SESSION
        )

    assert caught.value.failure is FetchFailure.NEEDS_SCRIPT


async def test_closing_the_reader_closes_the_browser() -> None:
    renderer = _Renderer(RENDERED)
    reader = _reader(SHELL, renderer, SequencedBackend())

    await reader.aclose()

    assert renderer.closed
