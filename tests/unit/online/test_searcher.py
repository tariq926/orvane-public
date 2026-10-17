"""Answering from search results: cited sources, the cache, and offline (4.4)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fakes.scripted_backend import SequencedBackend, sequenced_model_client

from orvane.cognition.backend import StreamChunk
from orvane.glassbox.egress_gate import Purpose, async_client
from orvane.glassbox.flow_policy import shipped_flow_policy
from orvane.glassbox.handles import HandleStore
from orvane.kernel.events import SessionId
from orvane.online.reader import render
from orvane.online.search import SearchCache, SearchError, SearchSettings
from orvane.online.searcher import NONE_SAY, SearchReading, WebSearcher

SESSION = SessionId("ses_search")
SETTINGS = SearchSettings(backend="searxng", base_url="http://127.0.0.1:8888", max_results=6)
RESULTS = [
    {"title": "Budget passed", "url": "https://www.bbc.com/news/a", "content": "MPs passed it."},
    {"title": "Budget vote", "url": "https://www.reuters.com/world/b", "content": "A late vote."},
    {"title": "Unrelated", "url": "https://other.example/c", "content": "Football."},
]


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 10, 18, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def _service(results: list[dict[str, str]], unresponsive: list[list[str]] | None = None):
    calls: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        body = {"results": results, "unresponsive_engines": unresponsive or []}
        return httpx.Response(
            200, text=json.dumps(body), headers={"content-type": "application/json"}
        )

    return answer, calls


def _reading(answered: bool, answer: str, sources: list[int]) -> tuple[StreamChunk, ...]:
    return (StreamChunk(json.dumps({"answered": answered, "answer": answer, "sources": sources})),)


def _searcher(handler, model: SequencedBackend, cache: SearchCache) -> WebSearcher:
    client = async_client(Purpose.WEB_SEARCH, transport=httpx.MockTransport(handler))
    return WebSearcher(client, sequenced_model_client(model), SETTINGS, cache)


async def test_an_answer_names_the_sites_it_cited() -> None:
    handler, _ = _service(RESULTS)
    model = SequencedBackend(_reading(True, "The budget passed late.", [1, 2]))
    store = HandleStore()
    searcher = _searcher(handler, model, SearchCache())

    answer = await searcher.search(
        {"query": "kenya budget", "category": "news"},
        store=store,
        session=SESSION,
        request="did the budget pass?",
    )

    said = render(answer, store=store, policy=shipped_flow_policy())
    assert said == "From www.bbc.com and www.reuters.com: The budget passed late."
    assert "did the budget pass?" in json.dumps(model.bodies)


async def test_results_none_of_which_answer_say_so() -> None:
    handler, _ = _service(RESULTS)
    store = HandleStore()
    searcher = _searcher(handler, SequencedBackend(_reading(False, "", [])), SearchCache())

    answer = await searcher.search({"query": "q"}, store=store, session=SESSION, request="q")

    assert render(answer, store=store, policy=shipped_flow_policy()) == NONE_SAY


async def test_fresh_results_are_used_without_searching_again() -> None:
    handler, calls = _service(RESULTS)
    model = SequencedBackend(_reading(True, "a", [1]), _reading(True, "b", [1]))
    searcher = _searcher(handler, model, SearchCache(clock=_Clock()))

    for _ in range(2):
        await searcher.search({"query": "same"}, store=HandleStore(), session=SESSION, request="x")

    assert len(calls) == 1


async def test_offline_with_saved_results_answers_and_says_they_may_be_outdated() -> None:
    clock = _Clock()
    cache = SearchCache(clock=clock)
    online, _ = _service(RESULTS)
    model = SequencedBackend(_reading(True, "Old news.", [1]), _reading(True, "Old news.", [1]))
    await _searcher(online, model, cache).search(
        {"query": "kenya", "category": "news"}, store=HandleStore(), session=SESSION, request="x"
    )
    clock.now += timedelta(hours=2)
    offline, _ = _service([], [["google", "timeout"]])
    store = HandleStore()

    answer = await _searcher(offline, model, cache).search(
        {"query": "kenya", "category": "news"}, store=store, session=SESSION, request="x"
    )

    said = render(answer, store=store, policy=shipped_flow_policy())
    assert said.startswith("From www.bbc.com: Old news.")
    assert "may be outdated" in said
    assert answer.saved_at == datetime(2026, 10, 18, 9, 0, tzinfo=UTC)


async def test_offline_with_nothing_saved_is_an_offline_error() -> None:
    offline, _ = _service([], [["google", "timeout"]])
    searcher = _searcher(offline, SequencedBackend(), SearchCache())

    with pytest.raises(SearchError) as caught:
        await searcher.search({"query": "q"}, store=HandleStore(), session=SESSION, request="q")

    assert caught.value.offline


async def test_cited_numbers_outside_the_results_are_ignored() -> None:
    handler, _ = _service(RESULTS)
    store = HandleStore()
    searcher = _searcher(handler, SequencedBackend(_reading(True, "x", [9, 2, 2])), SearchCache())

    answer = await searcher.search({"query": "q"}, store=store, session=SESSION, request="q")

    assert render(answer, store=store, policy=shipped_flow_policy()).startswith(
        "From www.reuters.com: "
    )


def test_the_quarantine_output_is_closed_and_bounded() -> None:
    assert SearchReading.model_json_schema()["additionalProperties"] is False
