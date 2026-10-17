"""Reading a web page end to end: planner → gate → quarantine → handle → the user (4.3)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from fakes.daemon import open_daemon_services
from fakes.scripted_backend import SequencedBackend

from orvane.cognition.backend import StreamChunk
from orvane.cognition.messages import ToolCall
from orvane_daemon.utterance import Denied, Replied, handle_utterance

PAGE = (
    "<html><body><h1>Weather</h1>"
    "<p>Heavy rain is expected in Nairobi this afternoon.</p></body></html>"
)
REASONER = "qwen3:4b"
QUARANTINE = "qwen3:1.7b"


def _web(html: str = PAGE) -> httpx.MockTransport:
    def serve(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html"}, text=html)

    return httpx.MockTransport(serve)


def _read(url: str = "https://news.example/weather") -> tuple[StreamChunk, ...]:
    call = ToolCall(name="web_read", arguments={"url": url, "question": "Will it rain?"})
    return (StreamChunk("", (call,)),)


def _answer(answered: bool, answer: str) -> tuple[StreamChunk, ...]:
    return (StreamChunk(json.dumps({"answered": answered, "answer": answer})),)


def _all_text(bodies: list[dict[str, object]]) -> str:
    return json.dumps(bodies)


async def test_a_page_is_read_and_its_answer_said_with_its_source(tmp_path: Path) -> None:
    model = SequencedBackend(_read(), _answer(True, "Heavy rain this afternoon."))
    daemon = open_daemon_services(tmp_path, sequenced=model, web=_web())
    try:
        outcome = await handle_utterance(
            daemon.services, "read news.example/weather, will it rain?", principal="user:local"
        )
        events = list(daemon.services.ledger.iter_events())
    finally:
        daemon.close()

    assert outcome == Replied("From news.example: Heavy rain this afternoon.")
    assert "Heavy rain is expected" in _all_text(model.bodies_for(QUARANTINE))
    assert "Heavy rain" not in _all_text(model.bodies_for(REASONER))
    egress = [e.record.event for e in events if e.record.event.type == "egress.request"]
    assert [e.meta["allowed"] for e in egress] == [True]
    assert "news.example" not in json.dumps([e.meta for e in egress])


async def test_a_page_that_does_not_answer_says_so(tmp_path: Path) -> None:
    model = SequencedBackend(_read(), _answer(False, ""))
    daemon = open_daemon_services(tmp_path, sequenced=model, web=_web())
    try:
        outcome = await handle_utterance(daemon.services, "read it", principal="user:local")
    finally:
        daemon.close()

    assert outcome == Replied("That page doesn't say. (I read news.example.)")


async def test_a_page_on_this_computer_or_without_https_is_refused(tmp_path: Path) -> None:
    for index, url in enumerate(("http://news.example/", "https://127.0.0.1:11434/api/tags")):
        root = tmp_path / str(index)
        root.mkdir()
        model = SequencedBackend(_read(url))
        daemon = open_daemon_services(root, sequenced=model)
        try:
            outcome = await handle_utterance(daemon.services, "read it", principal="user:local")
        finally:
            daemon.close()

        assert outcome == Denied("EgressDeniedError")
        assert model.bodies_for(QUARANTINE) == []


async def test_a_page_that_cannot_be_read_says_why(tmp_path: Path) -> None:
    def missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    model = SequencedBackend(_read())
    daemon = open_daemon_services(tmp_path, sequenced=model, web=httpx.MockTransport(missing))
    try:
        outcome = await handle_utterance(daemon.services, "read it", principal="user:local")
    finally:
        daemon.close()

    assert outcome == Denied("FetchError")
