"""Scripted model backend for integration tests (no live Ollama)."""

from __future__ import annotations

import json
from collections.abc import Mapping

from pydantic import JsonValue

from fakes import FakeMonotonicClock, RecordingSink
from orvane.cognition.backend import StreamChunk
from orvane.cognition.client import ModelClient
from orvane.cognition.messages import StopReason
from orvane.cognition.tiers import ModelsConfig, Tier
from orvane.kernel.writer import EventWriter

MODELS_CONFIG = ModelsConfig.model_validate_json(
    json.dumps(
        {
            "backend": {
                "kind": "ollama",
                "base_url": "http://127.0.0.1:11434",
                "keep_alive": "30m",
                "trusted_users": [],
            },
            "default_model": "qwen3:4b",
            "tiers": {
                "router": {"model": "qwen3:0.6b", "temperature": 0.0, "num_ctx": 4096},
                "reasoner": {"model": "qwen3:4b", "temperature": 0.3, "num_ctx": 16384},
                "deep": {"model": "qwen3:4b", "temperature": 0.4, "num_ctx": 32768},
                "quarantine": {"model": "qwen3:1.7b", "temperature": 0.0, "num_ctx": 8192},
                "vision": {"model": None},
            },
        }
    ),
    strict=True,
)

STOP = StreamChunk("", stop_reason=StopReason.STOP)


class ScriptedBackend:
    """Yields fixed stream chunks for every request."""

    def __init__(self, *chunks: StreamChunk, error: Exception | None = None) -> None:
        self.chunks = chunks
        self.error = error
        self.bodies: list[dict[str, JsonValue]] = []
        self.closed = False

    async def stream(self, body: Mapping[str, JsonValue]):
        self.bodies.append(dict(body))
        try:
            for chunk in self.chunks:
                yield chunk
            if self.error is not None:
                raise self.error
        finally:
            self.closed = True


def scripted_model_client(backend: ScriptedBackend) -> ModelClient:
    """A real `ModelClient` over `backend`, recording its model calls to a throwaway sink."""
    sink = RecordingSink()
    writers = {tier: EventWriter(sink, actor=tier.actor) for tier in Tier if tier != Tier.VISION}
    return ModelClient(
        config=MODELS_CONFIG, backend=backend, clock=FakeMonotonicClock(), writers=writers
    )


class SequencedBackend:
    """Answers each request with the next scripted reply, then STOP, and records every body.

    For flows that call the model more than once, such as the planner and then the quarantine.
    """

    def __init__(self, *replies: tuple[StreamChunk, ...]) -> None:
        self.replies = list(replies)
        self.bodies: list[dict[str, JsonValue]] = []

    async def stream(self, body: Mapping[str, JsonValue]):
        self.bodies.append(dict(body))
        if not self.replies:
            raise AssertionError("the model was called more often than the test scripted")
        for chunk in self.replies.pop(0):
            yield chunk
        yield STOP

    def bodies_for(self, model: str) -> list[dict[str, JsonValue]]:
        """The request bodies sent to `model`."""
        return [body for body in self.bodies if body.get("model") == model]


def sequenced_model_client(backend: SequencedBackend) -> ModelClient:
    """A real `ModelClient` over `backend`, as `scripted_model_client` builds one."""
    sink = RecordingSink()
    writers = {tier: EventWriter(sink, actor=tier.actor) for tier in Tier if tier != Tier.VISION}
    return ModelClient(
        config=MODELS_CONFIG, backend=backend, clock=FakeMonotonicClock(), writers=writers
    )
