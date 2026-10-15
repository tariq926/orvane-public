"""Split a reply into sentences, so speech starts after the first one is synthesized.

Speaking sentence by sentence is what keeps "first audio out" inside the section 9.1 budget: the
first sentence plays while the rest are still being synthesized. The split is deliberately
simple (end punctuation followed by whitespace, or a line break); an occasional split after an
abbreviation such as "Dr." costs a short pause, never a lost word. Overlong sentences are cut at
a word boundary, so no single synthesis call grows without bound.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Final

MAX_SPOKEN_CHARS: Final = 400

_BOUNDARY: Final = re.compile(r"(?<=[.!?\u2026])\s+|\n+")


def split_sentences(text: str) -> tuple[str, ...]:
    """Return the sentences of `text` in order, stripped, non-blank and bounded in length.

    Args:
        text: A reply to speak.

    Returns:
        Pieces of at most `MAX_SPOKEN_CHARS` characters that together hold every
        non-whitespace character of `text`, in order.
    """
    return tuple(
        piece for sentence in _BOUNDARY.split(text) for piece in _bounded(sentence.strip())
    )


def _bounded(sentence: str) -> Iterator[str]:
    """Cut `sentence` into pieces no longer than `MAX_SPOKEN_CHARS`, preferring spaces."""
    rest = sentence
    while len(rest) > MAX_SPOKEN_CHARS:
        cut = rest.rfind(" ", 1, MAX_SPOKEN_CHARS + 1)
        if cut == -1:
            cut = MAX_SPOKEN_CHARS
        yield rest[:cut].rstrip()
        rest = rest[cut:].lstrip()
    if rest:
        yield rest
