"""Conversation memory end to end: a follow-up is planned with what was said before (U7-safe)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from fakes.daemon import open_daemon_services
from fakes.scripted_backend import SequencedBackend

from orvane.cognition.backend import StreamChunk
from orvane.cognition.messages import ToolCall
from orvane_daemon.stack import new_session_id
from orvane_daemon.utterance import Acted, Replied, handle_utterance

REASONER = "qwen3:4b"
PAGE = "<html><body><p>Heavy rain is expected in Nairobi this afternoon.</p></body></html>"
FIRST = "I'm at the Microsoft ADC headquarters in Nairobi. I heard they are shutting down."


def _web() -> httpx.MockTransport:
    def serve(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/html"}, text=PAGE)

    return httpx.MockTransport(serve)


def _say(text: str) -> tuple[StreamChunk, ...]:
    return (StreamChunk(text),)


def _messages(body: dict[str, Any]) -> list[tuple[str, str]]:
    return [(message["role"], message.get("content") or "") for message in body["messages"]]


async def test_a_follow_up_is_planned_with_what_was_said_before(tmp_path: Path) -> None:
    model = SequencedBackend(_say("Noted. Do you want me to look it up?"), _say("Let me check."))
    daemon = open_daemon_services(tmp_path, sequenced=model)
    try:
        await handle_utterance(daemon.services, FIRST, principal="user:voice")
        await handle_utterance(
            daemon.services, "Why are they shutting down?", principal="user:voice"
        )
    finally:
        daemon.close()

    first, second = model.bodies_for(REASONER)
    assert [role for role, _ in _messages(second)] == ["system", "user"]
    request = _messages(second)[1][1]
    record, now = request.split("The user now says:")
    # The earlier turn is a record, in Orvane's words and the third person.
    assert f'The user said: "{FIRST}"' in record
    assert 'Orvane replied: "Noted. Do you want me to look it up?"' in record
    assert "Why are they shutting down?" in now
    # The fixed prefix is unchanged, so the runtime's prompt cache still holds it.
    assert _messages(first)[0] == _messages(second)[0]


async def test_a_page_read_is_remembered_by_what_was_read_not_what_it_said(
    tmp_path: Path,
) -> None:
    read = ToolCall(
        name="web_read",
        arguments={"url": "https://news.example/weather", "question": "Will it rain?"},
    )
    model = SequencedBackend(
        (StreamChunk("", (read,)),),
        (StreamChunk(json.dumps({"answered": True, "answer": "Heavy rain this afternoon."})),),
        _say("You asked about the weather."),
    )
    daemon = open_daemon_services(tmp_path, sequenced=model, web=_web())
    try:
        shown = await handle_utterance(
            daemon.services, "read news.example/weather, will it rain?", principal="user:local"
        )
        await handle_utterance(daemon.services, "what did I just ask you?", principal="user:local")
    finally:
        daemon.close()

    assert shown == Replied("From news.example: Heavy rain this afternoon.")
    second = model.bodies_for(REASONER)[-1]
    request = _messages(second)[1][1]
    assert "Orvane read the page https://news.example/weather and showed the user" in request
    assert "Heavy rain" not in json.dumps(second)


async def test_an_action_is_remembered_by_its_tool_and_outcome(tmp_path: Path) -> None:
    note = ToolCall(name="notes.create", arguments={"title": "Groceries", "body": "milk, bread"})
    model = SequencedBackend((StreamChunk("", (note,)),), _say("Done earlier."))
    daemon = open_daemon_services(tmp_path, sequenced=model)
    try:
        acted = await handle_utterance(
            daemon.services, "note groceries: milk, bread", principal="user:local"
        )
        await handle_utterance(daemon.services, "did that work?", principal="user:local")
    finally:
        daemon.close()

    assert isinstance(acted, Acted)
    request = _messages(model.bodies_for(REASONER)[-1])[1][1]
    assert "Orvane ran notes.create: done." in request


async def test_a_new_session_starts_a_fresh_conversation(tmp_path: Path) -> None:
    model = SequencedBackend(_say("Hello."), _say("Hi again."))
    daemon = open_daemon_services(tmp_path, sequenced=model)
    try:
        await handle_utterance(daemon.services, "hello", principal="user:local")
        daemon.services.session = new_session_id()
        await handle_utterance(daemon.services, "who am I?", principal="user:local")
    finally:
        daemon.close()

    request = _messages(model.bodies_for(REASONER)[-1])[1][1]
    assert "conversation so far" not in request
    assert "hello" not in request
