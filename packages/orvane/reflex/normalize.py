"""Normalisation of utterances and phrase templates into comparable tokens.

Utterances and templates go through the same function, so a template matches every spelling that
normalises like it: case, compatibility forms (full-width letters and digits, ligatures),
apostrophes and invisible formatting characters (zero-width spaces, soft hyphens) do not matter,
and any other punctuation or symbol separates words. Letters, marks and digits of every script are
kept, so grammars in any language work; a combining mark stranded at the start of a word (after
punctuation) is dropped. `%` is kept as a letter so `50%` stays one token.

Tokenising is idempotent: the words of `" ".join(tokenize(text))` are `tokenize(text)`.

Dropping format characters includes the zero-width non-joiner, which separates morphemes in
Persian and some Indic scripts. That merges such words, deliberately: both templates and
utterances are merged the same way, and a typed or pasted phrase matches with or without one.
"""

from __future__ import annotations

import unicodedata
from typing import Final, TypeAlias

from orvane.reflex.errors import UtteranceTooLongError

MAX_UTTERANCE_CHARS: Final = 1024
"""Most characters read from an utterance, checked before any work; spacing and punctuation can
make a short command long, so this is generous, and `MAX_TOKENS` is the real bound."""

MAX_TOKENS: Final = 32
"""Most words an utterance may normalise to; commands are short."""

Tokens: TypeAlias = tuple[str, ...]
"""Normalised words, in order."""

_APOSTROPHES: Final = frozenset("'\u2018\u2019\u02bc\uff07")
_WORD_CATEGORIES: Final = frozenset("LMN")
_WORD_SYMBOLS: Final = frozenset("%")
_MAX_ROUNDS: Final = 4


def tokenize(text: str) -> Tokens:
    """Return the normalised words of `text`, without bounds.

    Only for text whose length is already bounded (templates, app names); utterances go through
    `normalize`.
    """
    spaced = "".join(char if _is_word_char(char) else " " for char in _clean(text))
    words = (_without_leading_marks(word) for word in spaced.split())
    return tuple(word for word in words if word)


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


def _clean(text: str) -> str:
    """Drop invisible characters, then case-fold and NFKC-normalise, until nothing changes.

    One round is not always stable: dropping an apostrophe can let a mark compose with the letter
    before it, and folding can produce characters that NFKC rewrites, or an apostrophe. A few
    rounds settle every code point (tested over the BMP in several contexts, and checked over
    all planes in review), which keeps `tokenize` idempotent.
    """
    cleaned = text
    for _ in range(_MAX_ROUNDS):
        visible = "".join(char for char in cleaned if not _is_invisible(char))
        refolded = unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", visible).casefold())
        if refolded == cleaned:
            break
        cleaned = refolded
    return cleaned


def _is_invisible(char: str) -> bool:
    return char in _APOSTROPHES or unicodedata.category(char) == "Cf"


def _is_word_char(char: str) -> bool:
    return char in _WORD_SYMBOLS or unicodedata.category(char)[0] in _WORD_CATEGORIES


def _without_leading_marks(word: str) -> str:
    start = 0
    while start < len(word) and unicodedata.category(word[start])[0] == "M":
        start += 1
    return word[start:]
