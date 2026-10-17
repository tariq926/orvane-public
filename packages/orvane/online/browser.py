"""A read-only headless browser for pages built by scripts (4.5).

A browser makes its own requests (the page, its scripts, their data calls, redirects), which
never pass through Orvane's HTTP client. So every one is intercepted and put to the egress gate
(`egress_gate.admit`, purpose `web_browse`) before it may go, and aborted if refused. Only `GET`
and `HEAD` may go, so nothing on a page can submit a form or post anywhere; downloads, service
workers (which would bypass interception) and WebSockets are blocked, and images, fonts and media
are not loaded. Each page gets a fresh context that is discarded afterwards, and Chromium runs
with its sandbox on.

The rendered HTML is untrusted, and goes through the same pipeline as a fetched page.
"""

from __future__ import annotations

import importlib.util
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Protocol, final
from urllib.parse import urlsplit

from orvane.common.log import get_logger
from orvane.glassbox.egress_gate import (
    DenialReason,
    EgressDeniedError,
    EgressRecord,
    EgressRecorder,
    Purpose,
    Reach,
    Resolver,
    admit,
)

if TYPE_CHECKING:
    from playwright.async_api import Browser, Playwright, WebSocketRoute

_log = get_logger(__name__)

READ_METHODS: Final = frozenset({"GET", "HEAD"})
SKIPPED_RESOURCES: Final = frozenset({"image", "media", "font"})
LOCAL_SCHEMES: Final = frozenset({"data", "blob"})
"""Schemes that make no network request."""
RENDER_TIMEOUT_S: Final = 20.0
CHROMIUM_ERROR_PAGE: Final = "chrome-error:"
USER_AGENT: Final = "Orvane/0.4 (+https://github.com/tariq926/orvane; personal assistant)"
CHROMIUM_ARGS: Final = (
    "--dns-prefetch-disable",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--disable-background-networking",
    "--disable-sync",
    "--no-first-run",
)


class _Request(Protocol):
    @property
    def url(self) -> str: ...

    @property
    def method(self) -> str: ...

    @property
    def resource_type(self) -> str: ...


class _Route(Protocol):
    @property
    def request(self) -> _Request: ...

    async def abort(self) -> None: ...

    async def continue_(self) -> None: ...


@final
class BrowserGate:
    """Decides, for each request the browser wants to make, whether it may go."""

    def __init__(
        self, *, resolver: Resolver | None = None, recorder: EgressRecorder | None = None
    ) -> None:
        """Check addresses with `resolver` and record decisions with `recorder`."""
        self._resolver = resolver
        self._recorder = recorder

    async def route(self, route: _Route) -> None:
        """Let `route`'s request continue if it is a read the egress gate allows; else abort."""
        request = route.request
        if request.method not in READ_METHODS:
            await self._refused_write(request)
            await route.abort()
            return
        if request.resource_type in SKIPPED_RESOURCES:
            await route.abort()
            return
        if urlsplit(request.url).scheme in LOCAL_SCHEMES:
            await route.continue_()
            return
        try:
            await admit(
                Purpose.WEB_BROWSE,
                request.url,
                method=request.method,
                resolver=self._resolver,
                recorder=self._recorder,
            )
        except EgressDeniedError:
            await route.abort()
            return
        except ValueError:
            # Not a URL the gate can even parse (file:, chrome:, and the like): never allowed.
            await route.abort()
            return
        await route.continue_()

    async def _refused_write(self, request: _Request) -> None:
        """Record that a page tried to send something: worth seeing on the Privacy Dashboard."""
        if self._recorder is None:
            return
        await self._recorder.record(
            EgressRecord(
                Purpose.WEB_BROWSE,
                Reach.INTERNET,
                urlsplit(request.url).hostname or "",
                allowed=False,
                reason=DenialReason.METHOD,
            )
        )


@dataclass(frozen=True, slots=True)
class RenderedPage:
    """A page as the browser rendered it.

    Attributes:
        host: Where it finally came from.
        html: The rendered HTML; untrusted, and never shown in a representation.
    """

    host: str
    html: str = field(repr=False)


class Renderer(Protocol):
    """Renders a page in a read-only browser."""

    async def render(self, url: str) -> RenderedPage:
        """Render `url` and return its HTML.

        Raises:
            RenderError: It could not be rendered.
        """
        ...

    async def aclose(self) -> None:
        """Release the browser."""
        ...


class RenderError(Exception):
    """A page could not be rendered: it timed out, or the browser failed. Names no URL."""


@final
class PlaywrightRenderer:
    """A `Renderer` over headless Chromium, started on first use and kept for the daemon."""

    def __init__(self, gate: BrowserGate, *, timeout_s: float = RENDER_TIMEOUT_S) -> None:
        """Put every request to `gate`; give up on a page after `timeout_s`."""
        self._gate = gate
        self._timeout_ms = timeout_s * 1000
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None

    async def render(self, url: str) -> RenderedPage:
        """Render `url` in a fresh, discarded context, every request checked by the gate.

        Raises:
            RenderError: It timed out or the browser failed.
        """
        from playwright.async_api import Error as PlaywrightError  # noqa: PLC0415 - optional extra

        browser = await self._started()
        failed = False
        context = await browser.new_context(
            java_script_enabled=True,
            accept_downloads=False,
            service_workers="block",
            user_agent=USER_AGENT,
            permissions=[],
        )
        try:
            await context.route_web_socket(re.compile(".*"), _refuse_socket)
            await context.route("**/*", self._gate.route)
            page = await context.new_page()
            await page.goto(url, wait_until="networkidle", timeout=self._timeout_ms)
            html = await page.content()
            host = urlsplit(page.url).hostname or ""
            # A refused navigation (a form post) leaves Chromium's own error page.
            failed = page.url.startswith(CHROMIUM_ERROR_PAGE)
        except PlaywrightError:
            failed = True
        finally:
            await context.close()
        if failed:
            # Raised outside the handler so it chains nothing: Playwright errors quote the URL.
            raise RenderError("the page could not be rendered")
        return RenderedPage(host, html)

    async def aclose(self) -> None:
        """Close the browser and Playwright, if they were started."""
        if self._browser is not None:
            await self._browser.close()
        if self._playwright is not None:
            await self._playwright.stop()

    async def _started(self) -> Browser:
        if self._browser is None:
            from playwright.async_api import async_playwright  # noqa: PLC0415 - optional extra

            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=True, chromium_sandbox=True, args=list(CHROMIUM_ARGS)
            )
            _log.info("browser.started")
        return self._browser


async def _refuse_socket(socket: WebSocketRoute) -> None:
    """WebSockets are never opened: they would carry data the gate cannot see."""
    await socket.close()


def browser_available() -> bool:
    """Whether Playwright is installed (the optional `browser` extra).

    Its Chromium is found when first used; if it is missing, rendering fails as `RenderError`.
    """
    return importlib.util.find_spec("playwright") is not None
