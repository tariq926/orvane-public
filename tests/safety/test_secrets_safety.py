"""A secret is never read aloud, shown in a preview, or sent back in a typed reply."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fakes.daemon import DaemonUnderTest, open_daemon_services

from orvane.action.previews import preview
from orvane.action.registry import load_manifests
from orvane.cognition.backend import StreamChunk
from orvane.common.secrets_shield import SECRET_MARK
from orvane.voice.latency import Stage
from orvane.voice.live_transcript import display_text
from orvane_daemon.utterance import handle_utterance, outcome_body
from orvane_daemon.voice import DaemonTurnResponder

KEY = "ghp_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789"


class _Marks:
    def mark(self, stage: Stage) -> None:
        return None


@pytest.fixture
async def daemon(tmp_path: Path) -> AsyncIterator[DaemonUnderTest]:
    opened = open_daemon_services(
        tmp_path, StreamChunk(f"Sure. Your token is {KEY}. Your password is hunter2.")
    )
    yield opened
    opened.close()


async def test_a_secret_in_a_reply_is_never_read_aloud(daemon: DaemonUnderTest) -> None:
    responder = DaemonTurnResponder(daemon.services)

    spoken = [s async for s in responder.stream("what is my token", _Marks())]

    said = " ".join(spoken)
    assert KEY not in said and "hunter2" not in said
    assert "a secret" in said


async def test_a_secret_in_a_typed_reply_is_hidden(daemon: DaemonUnderTest) -> None:
    outcome = await handle_utterance(daemon.services, "what is my token", principal="user:local")

    body = outcome_body(outcome)
    assert KEY not in str(body) and "hunter2" not in str(body)
    assert SECRET_MARK in str(body)


def test_a_secret_never_reaches_a_preview_or_the_screen() -> None:
    manifest = {m.id: m for m in load_manifests()}["system.type_text"]

    shown = preview(manifest, {"text": f"my key {KEY}"}, home=Path("/h"), hold_s=10)

    assert KEY not in shown.summary
    assert KEY not in display_text(f"please paste {KEY}")
