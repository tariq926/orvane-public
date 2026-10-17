"""Turn a fetched page into plain text for the quarantine tier (4.3).

Only text a reader would see is kept: scripts, styles, templates, embedded graphics and comments
are dropped, block elements become line breaks, and whitespace is collapsed. Hidden text that is
still in the markup is kept; it reaches the quarantine tier only, which has no tools. The result
is cut to `MAX_PAGE_CHARS`, since a CPU model reads long prompts slowly.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Final

MAX_PAGE_CHARS: Final = 8000
_SKIPPED: Final = frozenset(
    {"script", "style", "noscript", "template", "svg", "math", "iframe", "object", "canvas"}
)
_BLOCKS: Final = frozenset(
    {
        "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt", "figcaption",
        "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "li",
        "main", "nav", "ol", "p", "pre", "section", "table", "td", "th", "title", "tr", "ul",
    }
)  # fmt: skip
_SPACES: Final = re.compile(r"[^\S\n]+")
"""Any run of whitespace but a line break, no-break spaces included."""


class _Visible(HTMLParser):
    """Collects the text a reader would see, with line breaks at block boundaries."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED:
            self._skipping += 1
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED:
            self._skipping = max(0, self._skipping - 1)
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            # In HTML a line break in the source is only whitespace; blocks make lines.
            self.parts.append(data.replace("\n", " "))


def page_text(body: str, *, content_type: str) -> str:
    """Return the visible text of `body`, at most `MAX_PAGE_CHARS` characters.

    Args:
        body: The decoded page.
        content_type: Its media type; anything but `text/plain` is parsed as HTML.
    """
    if content_type == "text/plain":
        raw = body
    else:
        parser = _Visible()
        parser.feed(body)
        parser.close()
        raw = "".join(parser.parts)
    lines = (_SPACES.sub(" ", line).strip() for line in raw.splitlines())
    return "\n".join(line for line in lines if line)[:MAX_PAGE_CHARS]
