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

MAX_PAGE_CHARS: Final = 40_000
"""The pool passages are chosen from (`passages.select_passages` keeps far less)."""
MIN_MAIN_CHARS: Final = 200
"""A `<main>` or `<article>` with less text than this is not trusted to be the content."""
_SKIPPED: Final = frozenset(
    {
        "script", "style", "noscript", "template", "svg", "math", "iframe", "object", "canvas",
        "nav", "aside", "footer", "form",
    }
)  # fmt: skip
"""Elements whose text is code, graphics or page furniture rather than content."""
_MAIN: Final = frozenset({"main", "article"})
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
        self.main: list[str] = []
        self.title: list[str] = []
        self._skipping = 0
        self._in_main = 0
        self._in_title = False

    def handle_starttag(self, tag: str, _attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED:
            self._skipping += 1
        elif tag in _MAIN:
            self._in_main += 1
        elif tag == "title":
            self._in_title = True
        if tag in _BLOCKS:
            self._append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED:
            self._skipping = max(0, self._skipping - 1)
        elif tag in _MAIN:
            self._in_main = max(0, self._in_main - 1)
        elif tag == "title":
            self._in_title = False
        if tag in _BLOCKS:
            self._append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            # In HTML a line break in the source is only whitespace; blocks make lines.
            self._append(data.replace("\n", " "))
            if self._in_title:
                self.title.append(data)

    def _append(self, text: str) -> None:
        self.parts.append(text)
        if self._in_main:
            self.main.append(text)

    def visible(self) -> str:
        """The main content with the title, when the page has enough of it; else everything."""
        main = "".join(self.main)
        if len(main.strip()) >= MIN_MAIN_CHARS:
            return "".join(self.title) + "\n" + main
        return "".join(self.parts)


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
        raw = parser.visible()
    lines = (_SPACES.sub(" ", line).strip() for line in raw.splitlines())
    return "\n".join(line for line in lines if line)[:MAX_PAGE_CHARS]
