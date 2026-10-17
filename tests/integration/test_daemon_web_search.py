"""Web search end to end: planner → gate → SearXNG → quarantine → the user, and offline (4.4)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fakes.daemon import open_daemon_services
from fakes.scripted_backend import SequencedBackend

from orvane.cognition.backend import StreamChunk
from orvane.cognition.messages import ToolCall
from orvane.online.search import SearchCache
from orvane_daemon.planner import OFFLINE_NOTE
from orvane_daemon.utterance import Denied, Replied, handle_utterance

REASONER = "qwen3:4b"
QUARANTINE = "qwen3:1.7b"
RESULTS = [
    {
        "title": "Budget passed",
        "url": "https://www.bbc.com/news/a",
        "content": "MPs passed it today.",
    },
    {"title": "Late vote", "url": "https://www.reuters.com/b", "content": "The vote ran late."},
]


class _Searxng:
    """The local search service; `online` switches whether its engines reach the web."""

    def __init__(self) -> None:
        self.online = True
        self.queries: list[str] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.queries.append(request.url.params["q"])
        body = (
            {"results": RESULTS, "unresponsive_engines": []}
            if self.online
            else {"results": [], "unresponsive_engines": [["google", "timeout"]]}
        )
        return httpx.Response(
            200, text=json.dumps(body), headers={"content-type": "application/json"}
        )


def _search(query: str = "kenya budget news", category: str = "news") -> tuple[StreamChunk, ...]:
    call = ToolCall(name="web_search", arguments={"query": query, "category": category})
    return (StreamChunk("", (call,)),)


def _reading(answer: str, sources: list[int]) -> tuple[StreamChunk, ...]:
    return (StreamChunk(json.dumps({"answered": True, "answer": answer, "sources": sources})),)


def _text(bodies: list[dict[str, object]]) -> str:
    return json.dumps(bodies)


async def test_the_news_is_answered_with_its_sources(tmp_path: Path) -> None:
    searxng = _Searxng()
    model = SequencedBackend(_search(), _reading("The budget passed after a late vote.", [1, 2]))
    daemon = open_daemon_services(tmp_path, sequenced=model, searxng=searxng.transport())
    try:
        outcome = await handle_utterance(
            daemon.services, "what's in today's news?", principal="user:local"
        )
    finally:
        daemon.close()

    assert outcome == Replied(
        "From www.bbc.com and www.reuters.com: The budget passed after a late vote."
    )
    assert "MPs passed it today." in _text(model.bodies_for(QUARANTINE))
    assert "MPs passed" not in _text(model.bodies_for(REASONER))
    assert "late vote" not in _text(model.bodies_for(REASONER))


async def test_offline_with_nothing_saved_answers_from_knowledge_and_says_so(
    tmp_path: Path,
) -> None:
    searxng = _Searxng()
    searxng.online = False
    model = SequencedBackend(_search("capital of kenya", "general"), (StreamChunk("Nairobi."),))
    daemon = open_daemon_services(tmp_path, sequenced=model, searxng=searxng.transport())
    try:
        outcome = await handle_utterance(
            daemon.services, "what is the capital of Kenya?", principal="user:local"
        )
    finally:
        daemon.close()

    assert outcome == Replied(f"Nairobi. {OFFLINE_NOTE}")
    assert model.bodies_for(QUARANTINE) == []
    offline_call = model.bodies_for(REASONER)[1]
    assert "tools" not in offline_call


async def test_offline_after_a_search_answers_from_saved_results_marked_outdated(
    tmp_path: Path,
) -> None:
    now = [datetime(2026, 10, 18, 9, 0, tzinfo=UTC)]
    searxng = _Searxng()
    model = SequencedBackend(
        _search(),
        _reading("The budget passed.", [1]),
        _search(),
        _reading("The budget passed.", [1]),
    )
    daemon = open_daemon_services(
        tmp_path,
        sequenced=model,
        searxng=searxng.transport(),
        search_cache=SearchCache(clock=lambda: now[0]),
    )
    try:
        await handle_utterance(daemon.services, "news?", principal="user:local")
        now[0] += timedelta(hours=3)
        searxng.online = False
        outcome = await handle_utterance(daemon.services, "news?", principal="user:local")
    finally:
        daemon.close()

    assert isinstance(outcome, Replied)
    assert outcome.text.startswith("From www.bbc.com: The budget passed.")
    assert "may be outdated" in outcome.text


async def test_a_query_carrying_personal_data_never_leaves(tmp_path: Path) -> None:
    searxng = _Searxng()
    model = SequencedBackend(_search("who emailed me at me@example.org", "general"))
    daemon = open_daemon_services(tmp_path, sequenced=model, searxng=searxng.transport())
    try:
        outcome = await handle_utterance(daemon.services, "search my email", principal="user:local")
    finally:
        daemon.close()

    assert outcome == Denied("EgressDeniedError")
    assert searxng.queries == []
