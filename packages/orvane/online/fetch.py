"""Fetch one web page through the egress gate, as untrusted text (4.3).

The client must be the gate's `web_fetch` client, so where the request may go (and every
redirect) is the gate's decision. This module bounds what is read: readable media types only,
at most `MAX_PAGE_BYTES`, decoded by the declared charset, then reduced to visible text. The
result is `UntrustedText`, which only the quarantine tier can read. Failures name a reason,
never the URL, and chain nothing that could quote it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

import httpx

from orvane.cognition.messages import UntrustedText
from orvane.common.errors import OrvaneError
from orvane.online.page_text import page_text
from orvane.online.passages import select_passages

MAX_PAGE_BYTES: Final = 2 << 20
SCRIPT_SHELL_CHARS: Final = 200
"""A page with scripts and less visible text than this is probably built by its scripts."""
READABLE_TYPES: Final = frozenset({"text/html", "application/xhtml+xml", "text/plain"})
WEB_SOURCE: Final = "web"
_HEADERS: Final = {
    "accept": "text/html,application/xhtml+xml,text/plain;q=0.9",
    # Sites such as Wikimedia refuse anonymous agents; the project URL is how to reach us.
    "user-agent": "Orvane/0.4 (+https://github.com/tariq926/orvane; personal assistant)",
}


class FetchFailure(StrEnum):
    """Why a page could not be read."""

    UNREACHABLE = "unreachable"
    ERROR_STATUS = "error_status"
    NOT_A_PAGE = "not_a_page"
    EMPTY = "empty"
    NEEDS_SCRIPT = "needs_script"
    """Almost no text, and scripts: the page is built in a browser (4.5)."""


class FetchError(OrvaneError):
    """A page could not be read. It names the reason, never the URL.

    Attributes:
        failure: Why.
    """

    def __init__(self, failure: FetchFailure) -> None:
        """Record why."""
        super().__init__(f"the page could not be read: {failure}")
        self.failure = failure


@dataclass(frozen=True, slots=True)
class FetchedPage:
    """A page's visible text, untrusted, and the host it finally came from.

    Attributes:
        host: The host after redirects; shown to the user as the source.
        text: The visible text; only the quarantine tier can read it.
        read_bytes: How many bytes of the body were read (at most `MAX_PAGE_BYTES`).
    """

    host: str
    text: UntrustedText
    read_bytes: int
    thin: bool = False
    """Little text and scripts: a browser might show more."""
    chars: int = 0
    """How much text was kept, for comparing versions without unwrapping it."""


async def fetch_page(
    client: httpx.AsyncClient, url: str, *, focus: str | None = None
) -> FetchedPage:
    """Fetch `url` with the gate's `web_fetch` client and reduce it to what is worth reading.

    The visible text is cut to the passages most relevant to `focus` (the user's question), or
    to the page's opening without one, before it is wrapped as untrusted: once wrapped, only
    the quarantine tier can read it.

    Raises:
        EgressDeniedError: The gate refused the request or a redirect.
        FetchError: The page could not be reached, answered with an error, is not a readable
            page, or holds no text.
    """
    failure: FetchFailure | None = None
    try:
        async with client.stream("GET", url, headers=_HEADERS) as response:
            if response.status_code >= httpx.codes.BAD_REQUEST:
                raise FetchError(FetchFailure.ERROR_STATUS)
            media = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if media not in READABLE_TYPES:
                raise FetchError(FetchFailure.NOT_A_PAGE)
            body = await _bounded(response)
            host = response.url.host
            encoding = response.charset_encoding or "utf-8"
    except httpx.HTTPError:
        failure = FetchFailure.UNREACHABLE
    if failure is not None:
        # Raised outside the handler so it chains nothing: httpx errors quote the URL.
        raise FetchError(failure)
    try:
        decoded = body.decode(encoding, errors="replace")
    except LookupError:
        decoded = body.decode("utf-8", errors="replace")
    text = page_text(decoded, content_type=media)
    scripted = media != "text/plain" and "<script" in decoded.lower()
    if not text:
        raise FetchError(FetchFailure.NEEDS_SCRIPT if scripted else FetchFailure.EMPTY)
    chosen = select_passages(text, focus)
    return FetchedPage(
        host,
        UntrustedText(source=WEB_SOURCE, text=chosen),
        len(body),
        thin=scripted and len(text) < SCRIPT_SHELL_CHARS,
        chars=len(chosen),
    )


def page_from_html(host: str, html: str, *, focus: str | None) -> FetchedPage:
    """Reduce HTML a browser rendered to what is worth reading, as `fetch_page` does.

    Raises:
        FetchError: The rendered page holds no text.
    """
    text = page_text(html, content_type="text/html")
    if not text:
        raise FetchError(FetchFailure.EMPTY)
    chosen = select_passages(text, focus)
    return FetchedPage(
        host, UntrustedText(source=WEB_SOURCE, text=chosen), len(html.encode()), chars=len(chosen)
    )


async def _bounded(response: httpx.Response) -> bytes:
    """Read at most `MAX_PAGE_BYTES` of the body; the rest is never read."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        chunks.append(chunk[: MAX_PAGE_BYTES - size])
        size += len(chunks[-1])
        if size >= MAX_PAGE_BYTES:
            break
    return b"".join(chunks)
