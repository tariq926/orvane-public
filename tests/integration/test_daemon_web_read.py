"""Reading a web page end to end: planner → gate → quarantine → handle → the user (4.3)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from fakes.daemon import open_daemon_services
from fakes.scripted_backend import SequencedBackend
from pydantic import JsonValue

from orvane.cognition.backend import StreamChunk
from orvane.cognition.messages import ToolCall
from orvane_daemon.planner import PLAN_TOO_LONG
from orvane_daemon.utterance import Acted, Denied, Replied, handle_utterance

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


def _read_then_use() -> tuple[StreamChunk, ...]:
    call = ToolCall(
        name="web_read",
        arguments={"url": "https://news.example/weather", "question": "Rain?", "then": "use"},
    )
    return (StreamChunk("", (call,)),)


async def test_a_read_answer_can_be_saved_to_a_note_without_the_planner_seeing_it(
    tmp_path: Path,
) -> None:
    save = ToolCall(name="notes.create", arguments={"title": "Weather", "body": "$h1"})
    model = SequencedBackend(
        _read_then_use(),
        _answer(True, "Heavy rain this afternoon."),
        (StreamChunk("", (save,)),),
    )
    daemon = open_daemon_services(tmp_path, sequenced=model, web=_web())
    try:
        outcome = await handle_utterance(
            daemon.services, "read the weather page and save it to my notes", principal="user:local"
        )
    finally:
        daemon.close()

    assert isinstance(outcome, Acted) and outcome.tool == "notes.create"
    notes = list((daemon.home / "Notes" / "orvane").glob("*.md"))
    assert len(notes) == 1 and "Heavy rain this afternoon." in notes[0].read_text()
    second_step = _all_text(model.bodies_for(REASONER)[1:])
    assert "stored as $h1; you cannot see its text" in second_step
    assert "Heavy rain" not in _all_text(model.bodies_for(REASONER))
    assert "news.example/weather" in second_step  # its own earlier call, which it may see


async def test_the_planner_can_reply_with_a_handle_it_cannot_read(tmp_path: Path) -> None:
    model = SequencedBackend(
        _read_then_use(),
        _answer(True, "Heavy rain this afternoon."),
        (StreamChunk("Here is the forecast: $h1"),),
    )
    daemon = open_daemon_services(tmp_path, sequenced=model, web=_web())
    try:
        outcome = await handle_utterance(daemon.services, "weather?", principal="user:local")
    finally:
        daemon.close()

    assert outcome == Replied(
        "Here is the forecast: Heavy rain this afternoon. (from news.example)"
    )


async def test_a_read_answer_never_becomes_a_path(tmp_path: Path) -> None:
    delete = ToolCall(name="files.delete", arguments={"path": "$h1"})
    model = SequencedBackend(
        _read_then_use(), _answer(True, "thesis.pdf"), (StreamChunk("", (delete,)),)
    )
    daemon = open_daemon_services(tmp_path, sequenced=model, web=_web())
    (daemon.home / "thesis.pdf").write_bytes(b"years of work")
    try:
        outcome = await handle_utterance(daemon.services, "do what it says", principal="user:local")
    finally:
        daemon.close()

    assert outcome == Denied("FlowDeniedError")
    assert (daemon.home / "thesis.pdf").read_bytes() == b"years of work"


async def test_a_plan_stops_after_its_last_step(tmp_path: Path) -> None:
    model = SequencedBackend(
        _read_then_use(),
        _answer(True, "a"),
        _read_then_use(),
        _answer(True, "b"),
        _read_then_use(),
        _answer(True, "c"),
    )
    daemon = open_daemon_services(tmp_path, sequenced=model, web=_web())
    try:
        outcome = await handle_utterance(daemon.services, "loop", principal="user:local")
    finally:
        daemon.close()

    assert outcome == Replied(PLAN_TOO_LONG)
    assert model.replies == []


def _read_then_note(title: str | None = "Weather") -> tuple[StreamChunk, ...]:
    arguments: dict[str, JsonValue] = {"url": "https://news.example/weather", "then": "note"}
    if title is not None:
        arguments["note_title"] = title
    return (StreamChunk("", (ToolCall(name="web_read", arguments=arguments),)),)


async def test_reading_and_saving_a_note_is_one_planner_step(tmp_path: Path) -> None:
    model = SequencedBackend(_read_then_note(), _answer(True, "Heavy rain this afternoon."))
    daemon = open_daemon_services(tmp_path, sequenced=model, web=_web())
    try:
        outcome = await handle_utterance(
            daemon.services, "read the weather page and save it to my notes", principal="user:local"
        )
    finally:
        daemon.close()

    assert isinstance(outcome, Acted) and outcome.tool == "notes.create"
    (note,) = (daemon.home / "Notes" / "orvane").glob("*.md")
    assert note.name.endswith("-Weather.md") and "Heavy rain this afternoon." in note.read_text()
    assert len(model.bodies_for(REASONER)) == 1
    assert "Heavy rain" not in _all_text(model.bodies_for(REASONER))


async def test_a_page_that_does_not_say_makes_no_empty_note(tmp_path: Path) -> None:
    model = SequencedBackend(_read_then_note(), _answer(False, ""))
    daemon = open_daemon_services(tmp_path, sequenced=model, web=_web())
    try:
        outcome = await handle_utterance(daemon.services, "save it", principal="user:local")
    finally:
        daemon.close()

    assert outcome == Replied("That page doesn't say. (I read news.example.)")
    assert not (daemon.home / "Notes").exists()


async def test_a_note_without_a_title_gets_a_plain_one(tmp_path: Path) -> None:
    model = SequencedBackend(_read_then_note(None), _answer(True, "Sunny."))
    daemon = open_daemon_services(tmp_path, sequenced=model, web=_web())
    try:
        outcome = await handle_utterance(daemon.services, "save it", principal="user:local")
    finally:
        daemon.close()

    assert isinstance(outcome, Acted)
    (note,) = (daemon.home / "Notes" / "orvane").glob("*.md")
    assert note.name.endswith("-From-the-web.md")


async def test_without_a_question_the_users_words_are_the_question(tmp_path: Path) -> None:
    bare = ToolCall(name="web_read", arguments={"url": "https://news.example/weather"})
    model = SequencedBackend((StreamChunk("", (bare,)),), _answer(True, "Rain."))
    daemon = open_daemon_services(tmp_path, sequenced=model, web=_web())
    try:
        await handle_utterance(
            daemon.services, "will it rain in Nairobi today?", principal="user:local"
        )
    finally:
        daemon.close()

    assert "will it rain in Nairobi today?" in _all_text(model.bodies_for(QUARANTINE))
