import pytest
from hypothesis import given
from hypothesis import strategies as st

from orvane.reflex.errors import UtteranceTooLongError
from orvane.reflex.normalize import MAX_TOKENS, MAX_UTTERANCE_CHARS, normalize, tokenize


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Volume UP", ("volume", "up")),
        ("\uff36\uff2f\uff2c\uff35\uff2d\uff25\u3000\uff15\uff10", ("volume", "50")),
        ("what's the time?", ("whats", "the", "time")),
        ("what\u2019s the time", ("whats", "the", "time")),
        ("set volume to 50%", ("set", "volume", "to", "50%")),
        ("open wi-fi settings...", ("open", "wi", "fi", "settings")),
        ("  stop\t\n", ("stop",)),
        ("Straße", ("strasse",)),
        ("cafe\u0301", ("café",)),
        ("fuﬁ", ("fufi",)),
        ("fungua muziki", ("fungua", "muziki")),
        ("volume 😀 up", ("volume", "up")),
        ("", ()),
        ("?!", ()),
    ],
)
def test_normalisation_folds_case_width_and_punctuation(
    text: str, expected: tuple[str, ...]
) -> None:
    assert normalize(text) == expected


def test_non_latin_scripts_keep_their_letters_and_marks() -> None:
    assert normalize("आवाज़ बढ़ाओ") == ("आवाज़", "बढ़ाओ")


def test_digits_of_every_script_are_kept() -> None:
    arabic_indic_fifty = "\u0665\u0660"
    assert normalize(f"volume {arabic_indic_fifty}") == ("volume", arabic_indic_fifty)


def test_an_utterance_over_the_character_limit_is_refused_before_tokenising() -> None:
    normalize("a" * MAX_UTTERANCE_CHARS)
    with pytest.raises(UtteranceTooLongError):
        normalize("a" * (MAX_UTTERANCE_CHARS + 1))


def test_an_utterance_with_too_many_words_is_refused() -> None:
    normalize(" ".join(["a"] * MAX_TOKENS))
    with pytest.raises(UtteranceTooLongError):
        normalize(" ".join(["a"] * (MAX_TOKENS + 1)))


@given(st.text(max_size=64))
def test_normalising_twice_changes_nothing(text: str) -> None:
    once = tokenize(text)
    assert tokenize(" ".join(once)) == once
    assert all(word and " " not in word for word in once)
