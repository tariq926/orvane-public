"""Every request of the daemon's web client is recorded: where it went, never in plaintext (U14)."""

from __future__ import annotations

from collections.abc import Sequence

import httpx
import pytest

from orvane.glassbox.egress_events import (
    EGRESS_EVENT_SPECS,
    EGRESS_REQUEST_EVENT_TYPE,
    egress_draft,
)
from orvane.glassbox.egress_gate import (
    DenialReason,
    EgressDeniedError,
    EgressRecord,
    Purpose,
    Reach,
    async_client,
)
from orvane.kernel.data_classes import DataClass
from orvane.kernel.errors import LedgerClosedError
from orvane.kernel.events import SessionId

SESSION = SessionId("ses_egress")


class _Recorder:
    def __init__(self) -> None:
        self.records: list[EgressRecord] = []

    async def record(self, entry: EgressRecord) -> None:
        self.records.append(entry)


def _public(_host: str) -> Sequence[str]:
    return ["93.184.215.14"]


async def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, text="ok", request=request)


async def test_an_allowed_web_request_is_recorded_with_its_host() -> None:
    recorder = _Recorder()
    async with async_client(
        Purpose.WEB_FETCH,
        transport=httpx.MockTransport(_ok),
        resolver=_public,
        recorder=recorder,
    ) as gated:
        await gated.get("https://news.example/today?page=2")

    assert recorder.records == [
        EgressRecord(Purpose.WEB_FETCH, Reach.INTERNET, "news.example", allowed=True)
    ]


async def test_a_refused_request_is_recorded_with_its_reason() -> None:
    recorder = _Recorder()
    async with async_client(
        Purpose.WEB_FETCH,
        transport=httpx.MockTransport(_ok),
        resolver=_public,
        recorder=recorder,
    ) as gated:
        with pytest.raises(EgressDeniedError):
            await gated.get("https://127.0.0.1/admin")

    assert recorder.records == [
        EgressRecord(
            Purpose.WEB_FETCH,
            Reach.INTERNET,
            "127.0.0.1",
            allowed=False,
            reason=DenialReason.NOT_PUBLIC_ADDRESS,
        )
    ]


@pytest.mark.parametrize("url", ["http://news.example/", "https://news.example/?to=me%40x.org"])
async def test_web_fetch_is_https_carrying_public_data_only(url: str) -> None:
    async with async_client(
        Purpose.WEB_FETCH, transport=httpx.MockTransport(_ok), resolver=_public
    ) as gated:
        with pytest.raises(EgressDeniedError):
            await gated.get(url)


def test_the_host_is_only_in_the_encrypted_payload() -> None:
    entry = EgressRecord(Purpose.WEB_FETCH, Reach.INTERNET, "news.example", allowed=True)

    draft = egress_draft(entry, session=SESSION)

    assert draft.type == EGRESS_REQUEST_EVENT_TYPE
    assert draft.data_class is DataClass.PERSONAL
    assert draft.payload == {"host": "news.example"}
    assert "news.example" not in str(draft.meta)
    assert draft.meta == {
        "purpose": "web_fetch",
        "reach": "internet",
        "allowed": True,
        "reason": None,
    }


def test_the_event_type_is_declared_for_personal_data_only() -> None:
    (spec,) = EGRESS_EVENT_SPECS

    assert spec.event_type == EGRESS_REQUEST_EVENT_TYPE
    assert spec.data_classes == frozenset({DataClass.PERSONAL})


async def test_a_request_that_cannot_be_recorded_is_not_sent() -> None:
    sent: list[httpx.Request] = []

    async def record_and_answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, request=request)

    class _Broken:
        async def record(self, entry: EgressRecord) -> None:
            raise LedgerClosedError("closed")

    async with async_client(
        Purpose.WEB_FETCH,
        transport=httpx.MockTransport(record_and_answer),
        resolver=_public,
        recorder=_Broken(),
    ) as gated:
        with pytest.raises(LedgerClosedError):
            await gated.get("https://news.example/")

    assert sent == []
