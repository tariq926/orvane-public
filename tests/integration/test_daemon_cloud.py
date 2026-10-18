"""The Cloud Router end to end: off by default, used when asked, and falling back locally (4.7)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from fakes.daemon import open_daemon_services
from fakes.scripted_backend import SequencedBackend

from orvane.cloud_router.meter import CLOUD_CALL_EVENT_TYPE
from orvane.cognition.backend import StreamChunk
from orvane_daemon.utterance import Replied, handle_utterance

ON = "enabled: true\nprovider: gemini\nmodel: gemini-3.5-flash\nallow_personal: false\n"


class _Gemini:
    def __init__(self, text: str = "Lima.", status: int = 200) -> None:
        self.text = text
        self.status = status
        self.bodies: list[dict[str, object]] = []

    def transport(self) -> httpx.MockTransport:
        def answer(request: httpx.Request) -> httpx.Response:
            self.bodies.append(json.loads(request.content))
            reply = {
                "candidates": [
                    {"content": {"parts": [{"text": self.text}]}, "finishReason": "STOP"}
                ],
                "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 3},
            }
            return httpx.Response(self.status, json=reply)

        return httpx.MockTransport(answer)


async def test_asking_gemini_is_answered_by_the_cloud_and_metered(tmp_path: Path) -> None:
    gemini = _Gemini()
    local = SequencedBackend()
    daemon = open_daemon_services(
        tmp_path, sequenced=local, config_overrides={"cloud.yaml": ON}, cloud=gemini.transport()
    )
    try:
        outcome = await handle_utterance(
            daemon.services, "ask gemini what is the capital of Peru?", principal="user:local"
        )
        events = [e.record.event for e in daemon.services.ledger.iter_events()]
    finally:
        daemon.close()

    assert outcome == Replied("Lima.")
    assert local.bodies == []
    (sent,) = gemini.bodies
    assert "what is the capital of Peru?" in json.dumps(sent)
    assert "ask gemini" not in json.dumps(sent)
    (call,) = [e for e in events if e.type == CLOUD_CALL_EVENT_TYPE]
    assert call.meta["route"] == "cloud_public" and call.meta["input_tokens"] == 50


async def test_without_asking_planning_stays_local(tmp_path: Path) -> None:
    gemini = _Gemini()
    local = SequencedBackend((StreamChunk("Lima, locally."),))
    daemon = open_daemon_services(
        tmp_path, sequenced=local, config_overrides={"cloud.yaml": ON}, cloud=gemini.transport()
    )
    try:
        outcome = await handle_utterance(
            daemon.services, "capital of Peru?", principal="user:local"
        )
    finally:
        daemon.close()

    assert outcome == Replied("Lima, locally.")
    assert gemini.bodies == []


async def test_with_the_cloud_off_even_asking_stays_local(tmp_path: Path) -> None:
    local = SequencedBackend((StreamChunk("Lima, locally."),))
    daemon = open_daemon_services(tmp_path, sequenced=local)
    try:
        outcome = await handle_utterance(
            daemon.services, "ask gemini what is the capital of Peru?", principal="user:local"
        )
    finally:
        daemon.close()

    assert outcome == Replied("Lima, locally.")
    assert daemon.services.cloud_router is None


async def test_a_failing_cloud_falls_back_to_the_local_model(tmp_path: Path) -> None:
    gemini = _Gemini(status=429)
    local = SequencedBackend((StreamChunk("Lima, locally."),))
    daemon = open_daemon_services(
        tmp_path, sequenced=local, config_overrides={"cloud.yaml": ON}, cloud=gemini.transport()
    )
    try:
        outcome = await handle_utterance(
            daemon.services, "ask gemini capital of Peru?", principal="user:local"
        )
    finally:
        daemon.close()

    assert outcome == Replied("Lima, locally.")
    assert len(gemini.bodies) == 1


async def test_personal_data_in_a_public_cloud_request_never_leaves(tmp_path: Path) -> None:
    gemini = _Gemini()
    local = SequencedBackend((StreamChunk("Answered locally."),))
    daemon = open_daemon_services(
        tmp_path, sequenced=local, config_overrides={"cloud.yaml": ON}, cloud=gemini.transport()
    )
    try:
        outcome = await handle_utterance(
            daemon.services, "ask gemini to draft a reply to me@example.org", principal="user:local"
        )
    finally:
        daemon.close()

    assert outcome == Replied("Answered locally.")
    assert gemini.bodies == []


VOICE_FIRST = ON + "prefer_cloud_for_voice: true\n"


async def test_voice_first_sends_a_spoken_request_to_gemini_without_asking(tmp_path: Path) -> None:
    gemini = _Gemini(text="Lima, from the cloud.")
    local = SequencedBackend((StreamChunk("Lima, locally."),))
    daemon = open_daemon_services(
        tmp_path,
        sequenced=local,
        config_overrides={"cloud.yaml": VOICE_FIRST},
        cloud=gemini.transport(),
    )
    try:
        outcome = await handle_utterance(
            daemon.services, "what is the capital of Peru?", principal="user:voice"
        )
        events = [e.record.event for e in daemon.services.ledger.iter_events()]
    finally:
        daemon.close()

    assert outcome == Replied("Lima, from the cloud.")
    assert local.bodies == []
    (call,) = [e for e in events if e.type == CLOUD_CALL_EVENT_TYPE]
    assert call.meta["route"] == "cloud_personal"


async def test_voice_first_still_keeps_typed_requests_local(tmp_path: Path) -> None:
    gemini = _Gemini()
    local = SequencedBackend((StreamChunk("Lima, locally."),))
    daemon = open_daemon_services(
        tmp_path,
        sequenced=local,
        config_overrides={"cloud.yaml": VOICE_FIRST},
        cloud=gemini.transport(),
    )
    try:
        outcome = await handle_utterance(
            daemon.services, "what is the capital of Peru?", principal="user:local"
        )
    finally:
        daemon.close()

    assert outcome == Replied("Lima, locally.")
    assert gemini.bodies == []


async def test_voice_first_falls_back_to_local_when_gemini_fails(tmp_path: Path) -> None:
    gemini = _Gemini(status=503)
    local = SequencedBackend((StreamChunk("Lima, locally."),))
    daemon = open_daemon_services(
        tmp_path,
        sequenced=local,
        config_overrides={"cloud.yaml": VOICE_FIRST},
        cloud=gemini.transport(),
    )
    try:
        outcome = await handle_utterance(
            daemon.services, "capital of Peru?", principal="user:voice"
        )
    finally:
        daemon.close()

    assert outcome == Replied("Lima, locally.")
    assert len(gemini.bodies) == 1
