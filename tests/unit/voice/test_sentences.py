"""Splitting a reply into sentences to synthesize one at a time."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from orvane.voice.sentences import MAX_SPOKEN_CHARS, split_sentences


def test_a_reply_splits_at_sentence_ends() -> None:
    assert split_sentences("Done. I made the folder! Want anything else?") == (
        "Done.",
        "I made the folder!",
        "Want anything else?",
    )


def test_line_breaks_separate_sentences_without_punctuation() -> None:
    assert split_sentences("Volume set to 30\n\nAnything else") == (
        "Volume set to 30",
        "Anything else",
    )


def test_punctuation_inside_a_word_does_not_split() -> None:
    assert split_sentences("Version 0.1.0 is ready.") == ("Version 0.1.0 is ready.",)


def test_blank_replies_have_no_sentences() -> None:
    assert split_sentences("") == ()
    assert split_sentences("  \n\t ") == ()


def test_a_long_sentence_is_cut_at_a_word_boundary() -> None:
    sentence = " ".join(["word"] * 200)

    pieces = split_sentences(sentence)

    assert len(pieces) > 1
    assert all(len(piece) <= MAX_SPOKEN_CHARS for piece in pieces)
    assert all(not piece.startswith(" ") and not piece.endswith(" ") for piece in pieces)
    assert " ".join(pieces) == sentence


def test_a_long_run_without_spaces_is_cut_hard() -> None:
    run = "x" * (MAX_SPOKEN_CHARS * 2 + 5)

    assert split_sentences(run) == (
        "x" * MAX_SPOKEN_CHARS,
        "x" * MAX_SPOKEN_CHARS,
        "x" * 5,
    )


@given(st.text(max_size=2_000))
def test_pieces_are_bounded_non_blank_and_keep_every_visible_character(text: str) -> None:
    pieces = split_sentences(text)

    assert all(piece.strip() and len(piece) <= MAX_SPOKEN_CHARS for piece in pieces)
    assert "".join("".join(pieces).split()) == "".join(text.split())


def test_a_sentence_buffer_yields_each_sentence_as_soon_as_it_ends() -> None:
    from orvane.voice.sentences import SentenceBuffer

    buffer = SentenceBuffer()
    assert buffer.push("Done. I made") == ("Done.",)
    assert buffer.push(" the folder. Want") == ("I made the folder.",)
    assert buffer.flush() == ("Want",)


def test_a_sentence_buffer_flush_of_nothing_is_empty() -> None:
    from orvane.voice.sentences import SentenceBuffer

    assert SentenceBuffer().flush() == ()
