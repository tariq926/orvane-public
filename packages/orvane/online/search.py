"""Web search through the local SearXNG, with a short-lived cache (4.4).

SearXNG runs on loopback (`scripts/setup_searxng.sh`) and forwards each query to public search
engines; the egress gate's `web_search` route lets only Public data out. Results are web text,
so untrusted: they are bounded here, numbered for the quarantine tier, and never shown to the
planner. A query that cannot reach the web is told apart from one that found nothing, so the
daemon can answer offline honestly.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final, Literal, final

import httpx
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from orvane.cognition.tiers import loopback_http_url
from orvane.common.documents import DocumentError, read_document
from orvane.common.errors import OrvaneError

SEARCH_SETTINGS_FILENAME: Final = "search.yaml"
MAX_TITLE_CHARS: Final = 200
MAX_SNIPPET_CHARS: Final = 400
MAX_RESULTS: Final = 10
FRESH_FOR: Final = {
    "news": timedelta(minutes=15),
    "general": timedelta(hours=6),
}
"""How long cached results are used without searching again, by category."""
_SPACES: Final = re.compile(r"\s+")


class SearchCategory(StrEnum):
    """Which kind of results to search."""

    GENERAL = "general"
    NEWS = "news"


class SearchFailure(StrEnum):
    """Why a search found nothing to read."""

    SERVICE_UNAVAILABLE = "service_unavailable"
    """The local search service could not be reached (not running, or no network to it)."""
    OFFLINE = "offline"
    """The search service is up, but its engines could not reach the web."""
    NO_RESULTS = "no_results"
    ERROR_STATUS = "error_status"


class SearchError(OrvaneError):
    """A search found nothing to read. It names the reason, never the query.

    Attributes:
        failure: Why.
    """

    def __init__(self, failure: SearchFailure) -> None:
        """Record why."""
        super().__init__(f"the search found nothing to read: {failure}")
        self.failure = failure

    @property
    def offline(self) -> bool:
        """Whether the web looked unreachable, so an offline answer is in order."""
        return self.failure in {SearchFailure.SERVICE_UNAVAILABLE, SearchFailure.OFFLINE}


class SearchSettings(BaseModel):
    """`config/search.yaml`: where the local search service is."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    backend: Literal["searxng"]
    base_url: Annotated[str, AfterValidator(loopback_http_url)]
    max_results: Annotated[int, Field(ge=1, le=MAX_RESULTS)] = 6


def load_search_settings(path: Path) -> SearchSettings | None:
    """Load the search settings; None when the file is absent, so search is off.

    Raises:
        ValueError: The file exists but is not valid search settings (its message never quotes
            the file's contents).
    """
    if not path.exists():
        return None
    try:
        return SearchSettings.model_validate(read_document(path), strict=True)
    except (DocumentError, ValidationError):
        pass
    raise ValueError(f"{path.name} is not valid search settings")


@dataclass(frozen=True, slots=True)
class SearchHit:
    """One result: web text, untrusted, never shown in a representation.

    Attributes:
        title: The result's title.
        url: Its address.
        host: The address's host, shown to the user as a source.
        snippet: The engine's excerpt.
        published: When it was published, as the engine gave it, if it did.
    """

    title: str = field(repr=False)
    url: str = field(repr=False)
    host: str
    snippet: str = field(repr=False)
    published: str | None = field(default=None, repr=False)


async def search(
    client: httpx.AsyncClient,
    *,
    base_url: str,
    query: str,
    category: SearchCategory,
    max_results: int,
) -> tuple[SearchHit, ...]:
    """Search through the local SearXNG with the gate's `web_search` client.

    Raises:
        EgressDeniedError: The gate refused the query (for example, it carries personal data).
        SearchError: The service or the web was unreachable, or nothing was found.
    """
    failure: SearchFailure | None = None
    try:
        response = await client.get(
            f"{base_url.rstrip('/')}/search",
            params={"q": query, "format": "json", "categories": category.value},
        )
    except httpx.HTTPError:
        failure = SearchFailure.SERVICE_UNAVAILABLE
    if failure is not None:
        # Raised outside the handler so it chains nothing: httpx errors quote the URL.
        raise SearchError(failure)
    if response.status_code >= httpx.codes.BAD_REQUEST:
        raise SearchError(SearchFailure.ERROR_STATUS)
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise SearchError(SearchFailure.ERROR_STATUS)
    hits = _hits(body.get("results"), max_results)
    if not hits:
        engines_failed = bool(body.get("unresponsive_engines"))
        raise SearchError(SearchFailure.OFFLINE if engines_failed else SearchFailure.NO_RESULTS)
    return hits


def numbered(hits: tuple[SearchHit, ...]) -> str:
    """The results as numbered lines for the quarantine tier, which cites them by number."""
    lines = []
    for number, hit in enumerate(hits, start=1):
        when = f", {hit.published}" if hit.published else ""
        lines.append(f"[{number}] {hit.title} — {hit.snippet} ({hit.host}{when})")
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class CachedHits:
    """Results from an earlier search.

    Attributes:
        hits: The results.
        saved_at: When they were fetched.
        fresh: Whether they are recent enough to use instead of searching.
    """

    hits: tuple[SearchHit, ...]
    saved_at: datetime
    fresh: bool


@final
class SearchCache:
    """Recent search results, in memory for the daemon's lifetime only.

    Never written to disk, so a cached query cannot outlive a forget of the session it came
    from. Entries are kept until replaced; staleness only decides whether to search again.
    """

    def __init__(self, *, clock: Callable[[], datetime] | None = None) -> None:
        """Time entries with `clock` (aware datetimes); the system clock by default."""
        self._clock = clock or (lambda: datetime.now(tz=UTC))
        self._entries: dict[tuple[SearchCategory, str], tuple[datetime, tuple[SearchHit, ...]]] = {}

    def put(self, query: str, category: SearchCategory, hits: tuple[SearchHit, ...]) -> None:
        """Remember `hits` for `query` in `category`, as of now."""
        self._entries[(category, _key(query))] = (self._clock(), hits)

    def get(self, query: str, category: SearchCategory) -> CachedHits | None:
        """Return the remembered results for `query` in `category`, fresh or not, or None."""
        entry = self._entries.get((category, _key(query)))
        if entry is None:
            return None
        saved_at, hits = entry
        fresh = self._clock() - saved_at <= FRESH_FOR[category.value]
        return CachedHits(hits, saved_at, fresh)


def _key(query: str) -> str:
    return _SPACES.sub(" ", query).strip().casefold()


def _hits(raw: object, limit: int) -> tuple[SearchHit, ...]:
    """Keep up to `limit` results that are web pages, each bounded."""
    if not isinstance(raw, list):
        return ()
    hits: list[SearchHit] = []
    for item in raw:
        hit = _hit(item)
        if hit is not None:
            hits.append(hit)
        if len(hits) == limit:
            break
    return tuple(hits)


def _hit(item: object) -> SearchHit | None:
    if not isinstance(item, dict):
        return None
    url, title = item.get("url"), item.get("title")
    if not isinstance(url, str) or not isinstance(title, str):
        return None
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.host:
        return None
    snippet = item.get("content")
    published = item.get("publishedDate")
    return SearchHit(
        title=_bounded(title, MAX_TITLE_CHARS),
        url=url,
        host=parsed.host,
        snippet=_bounded(snippet if isinstance(snippet, str) else "", MAX_SNIPPET_CHARS),
        published=published[:10] if isinstance(published, str) and published else None,
    )


def _bounded(text: str, limit: int) -> str:
    return _SPACES.sub(" ", text).strip()[:limit]
