"""Choose the passages of a page worth reading, within what a CPU model reads quickly (4.3).

Reading is the slow part of a page read: on a laptop CPU the model takes in about 16 tokens a
second, so a full article takes minutes. This picks, deterministically and without a model, the
lines that share the most words with the question, keeping the page's first line (usually its
title) and the page's order, up to `MAX_READ_CHARS`. With no question, or one the page never
mentions, it keeps the opening of the page, where a summary's material usually is.
"""

from __future__ import annotations

import re
from typing import Final

MAX_READ_CHARS: Final = 2400
"""About 650 tokens: roughly 40 seconds of reading on a 4-core laptop CPU."""
_WORD: Final = re.compile(r"[^\W_]+")
_STOP: Final = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from",
        "has", "have", "how", "i", "in", "is", "it", "its", "me", "my", "of", "on", "or",
        "page", "say", "says", "tell", "that", "the", "this", "to", "was", "were", "what",
        "when", "where", "which", "who", "why", "will", "with", "you", "your", "about",
        "please", "summarise", "summarize", "read", "then", "save", "note", "notes",
        "http", "https", "www", "com", "org", "net", "html", "wiki",
    }
)  # fmt: skip
"""Words that say nothing about what to look for."""
_PLURAL_FROM: Final = 4
"""Words of at least this many letters lose a final `s`, so "populations" finds "population"."""


def select_passages(text: str, question: str | None) -> str:
    """Return the lines of `text` most relevant to `question`, at most `MAX_READ_CHARS`."""
    if len(text) <= MAX_READ_CHARS:
        return text
    lines = text.splitlines()
    wanted = _terms(question or "")
    scores = [len(wanted & _terms(line)) for line in lines]
    if not wanted or max(scores, default=0) == 0:
        return _opening(lines)
    chosen = {0}
    used = len(lines[0])
    ranked = sorted(range(1, len(lines)), key=lambda index: (-scores[index], index))
    for index in ranked:
        if scores[index] == 0:
            break
        cost = len(lines[index]) + 1
        if used + cost <= MAX_READ_CHARS:
            chosen.add(index)
            used += cost
    return "\n".join(lines[index] for index in sorted(chosen))[:MAX_READ_CHARS]


def _opening(lines: list[str]) -> str:
    return "\n".join(lines)[:MAX_READ_CHARS]


def _terms(text: str) -> frozenset[str]:
    """The question's content words, lowercased, with a plural `s` dropped."""
    words = (word.lower() for word in _WORD.findall(text))
    return frozenset(
        word[:-1] if len(word) >= _PLURAL_FROM and word.endswith("s") else word
        for word in words
        if word not in _STOP and len(word) > 1
    )
