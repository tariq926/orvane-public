"""Split a reply into sentences, so speech starts after the first one is synthesized.

Speaking sentence by sentence is what keeps "first audio out" inside the section 9.1 budget: the
first sentence plays while the rest are still being synthesized (and, when the model streams,
while later sentences are still being generated). The split is deliberately simple (end
punctuation followed by whitespace, or a line break); an occasional split after an abbreviation
such as "Dr." costs a short pause, never a lost word. Overlong sentences are cut at a word
boundary, so no single synthesis call grows without bound.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Final, final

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


@final
class SentenceBuffer:
    """Accumulates streamed text and yields each sentence as soon as it is complete.

    Incomplete tails stay buffered until `flush`, so synthesis can start on the first sentence
    while the model is still writing the next.
    """

    def __init__(self) -> None:
        """Start empty."""
        self._buf = ""

    def push(self, text: str) -> tuple[str, ...]:
        """Append `text` and return any newly completed sentences."""
        if not text:
            return ()
        self._buf += text
        return self._take_ready(final=False)

    def flush(self) -> tuple[str, ...]:
        """Return every remaining sentence, including a final unfinished one."""
        ready = self._take_ready(final=True)
        self._buf = ""
        return ready

    def _take_ready(self, *, final: bool) -> tuple[str, ...]:
        parts = _BOUNDARY.split(self._buf)
        if not final and len(parts) <= 1:
            return ()
        if final:
            complete, self._buf = parts, ""
        else:
            *complete, self._buf = parts
        return tuple(
            piece
            for sentence in complete
            for piece in _bounded(sentence.strip())
            if sentence.strip()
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
