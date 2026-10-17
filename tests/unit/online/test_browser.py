"""The read-only browser's network rules, without a browser: what it may load, and not (4.5)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

import pytest

from orvane.glassbox.egress_gate import DenialReason, EgressRecord
from orvane.online.browser import BrowserGate


def _public(_host: str) -> Sequence[str]:
    return ["93.184.215.14"]


@dataclass
class _Recorder:
    records: list[EgressRecord] = field(default_factory=list)

    async def record(self, entry: EgressRecord) -> None:
        self.records.append(entry)


@dataclass
class _Request:
    url: str
    method: str = "GET"
    resource_type: str = "document"


@dataclass
class _Route:
    request: _Request
    outcome: str = "pending"

    async def abort(self) -> None:
        self.outcome = "aborted"

    async def continue_(self) -> None:
        self.outcome = "continued"


async def _decide(url: str, **request: str) -> str:
    route = _Route(_Request(url, **request))
    await BrowserGate(resolver=_public).route(route)
    return route.outcome


async def test_public_pages_and_their_scripts_load() -> None:
    assert await _decide("https://app.example/") == "continued"
    assert await _decide("https://cdn.example/app.js", resource_type="script") == "continued"
    assert await _decide("https://api.example/data", resource_type="fetch") == "continued"


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
async def test_nothing_but_reading_is_allowed(method: str) -> None:
    assert await _decide("https://app.example/form", method=method) == "aborted"


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1:11434/api/tags",
        "https://10.0.0.5/",
        "https://169.254.169.254/latest/meta-data",
        "http://app.example/",
        "https://app.example/?to=me%40example.org",
        "file:///etc/passwd",
    ],
)
async def test_requests_the_gate_refuses_are_aborted(url: str) -> None:
    assert await _decide(url, resource_type="fetch") == "aborted"


@pytest.mark.parametrize("kind", ["image", "media", "font"])
async def test_images_fonts_and_media_are_not_loaded(kind: str) -> None:
    assert await _decide("https://cdn.example/x", resource_type=kind) == "aborted"


async def test_inline_data_needs_no_network_and_loads() -> None:
    assert await _decide("data:text/html,<p>hi</p>") == "continued"
    assert await _decide("blob:https://app.example/1234", resource_type="script") == "continued"


async def test_every_network_decision_is_recorded() -> None:
    recorder = _Recorder()
    gate = BrowserGate(resolver=_public, recorder=recorder)
    for url in ("https://app.example/", "https://10.0.0.5/"):
        await gate.route(_Route(_Request(url)))

    assert [(r.host, r.allowed) for r in recorder.records] == [
        ("app.example", True),
        ("10.0.0.5", False),
    ]


async def test_a_page_trying_to_send_something_is_recorded() -> None:
    recorder = _Recorder()
    route = _Route(_Request("https://collect.example/x", method="POST"))

    await BrowserGate(resolver=_public, recorder=recorder).route(route)

    assert route.outcome == "aborted"
    assert [(r.host, r.allowed, r.reason) for r in recorder.records] == [
        ("collect.example", False, DenialReason.METHOD)
    ]
