"""Normalisation of utterances and phrase templates into comparable tokens.

Utterances and templates go through the same function, so a template matches every spelling that
normalises like it: case, compatibility forms (full-width letters and digits, ligatures) and
apostrophes do not matter, and any other punctuation or symbol separates words. Letters, marks and
digits of every script are kept, so grammars in any language work. `%` is kept as a letter so
`50%` stays one token.
"""

from __future__ import annotations

import unicodedata
from typing import Final, TypeAlias

from orvane.reflex.errors import UtteranceTooLongError

MAX_UTTERANCE_CHARS: Final = 256
"""Longest utterance considered; commands are short, and this bounds all matching work."""

MAX_TOKENS: Final = 32
"""Most words an utterance may normalise to."""

Tokens: TypeAlias = tuple[str, ...]
"""Normalised words, in order."""

_APOSTROPHES: Final = frozenset("'\u2018\u2019\u02bc")
_KEPT_CATEGORIES: Final = frozenset("LMN")
_KEPT_SYMBOLS: Final = frozenset("%")
_MAX_FOLD_ROUNDS: Final = 4


def tokenize(text: str) -> Tokens:
    """Return the normalised words of `text`, without bounds.

    Only for text whose length is already bounded (templates, app names); utterances go through
    `normalize`. Normalising the words again gives the same words.
    """
    folded = _fold(text)
    kept = ("" if char in _APOSTROPHES else char if _is_word_char(char) else " " for char in folded)
    return tuple("".join(kept).split())


def normalize(text: str) -> Tokens:
    """Return the normalised words of the utterance `text`.

    Raises:
        UtteranceTooLongError: If `text` is longer than `MAX_UTTERANCE_CHARS` characters (checked
            before any work) or has more than `MAX_TOKENS` words.
    """
    if len(text) > MAX_UTTERANCE_CHARS:
        raise UtteranceTooLongError(f"utterances may have at most {MAX_UTTERANCE_CHARS} characters")
    tokens = tokenize(text)
    if len(tokens) > MAX_TOKENS:
        raise UtteranceTooLongError(f"utterances may have at most {MAX_TOKENS} words")
    return tokens


def _fold(text: str) -> str:
    """Case-fold and NFKC-normalise `text` until it no longer changes.

    Case folding can produce characters that NFKC rewrites and the reverse, so one round is not
    always stable; a few rounds always are, which keeps `tokenize` idempotent.
    """
    folded = text
    for _ in range(_MAX_FOLD_ROUNDS):
        refolded = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", folded).casefold())
        if refolded == folded:
            break
        folded = refolded
    return folded


def _is_word_char(char: str) -> bool:
    return char in _KEPT_SYMBOLS or unicodedata.category(char)[0] in _KEPT_CATEGORIES
