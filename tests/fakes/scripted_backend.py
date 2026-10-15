"""Scripted model backend for integration tests (no live Ollama)."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import JsonValue

from orvane.cognition.backend import StreamChunk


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
