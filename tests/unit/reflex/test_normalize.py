import pytest
from hypothesis import given
from hypothesis import strategies as st

from orvane.reflex.errors import UtteranceTooLongError
from orvane.reflex.normalize import MAX_TOKENS, MAX_UTTERANCE_CHARS, normalize, tokenize

FULLWIDTH_VOLUME_50 = "\uff36\uff2f\uff2c\uff35\uff2d\uff25\u3000\uff15\uff10"
ARABIC_INDIC_FIFTY = "\u0665\u0660"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Volume UP", ("volume", "up")),
        (FULLWIDTH_VOLUME_50, ("volume", "50")),
        ("what's the time?", ("whats", "the", "time")),
        ("what\u2019s the time", ("whats", "the", "time")),
        ("what\uff07s the time", ("whats", "the", "time")),
        ("set volume to 50%", ("set", "volume", "to", "50%")),
        ("open wi-fi settings...", ("open", "wi", "fi", "settings")),
        ("  stop\t\n", ("stop",)),
        ("Straße", ("strasse",)),
        ("\u017ftop", ("stop",)),
        ("cafe\u0301", ("caf\u00e9",)),
        ("fu\ufb01", ("fufi",)),
        ("fungua muziki", ("fungua", "muziki")),
        ("volume \U0001f600 up", ("volume", "up")),
        ("", ()),
        ("?!", ()),
    ],
)
def test_normalisation_folds_case_width_and_punctuation(
    text: str, expected: tuple[str, ...]
) -> None:
    assert normalize(text) == expected


@pytest.mark.parametrize("text", ["st\u200bop", "s\u00adtop", "st\u2060op", "\ufeffstop"])
def test_invisible_formatting_characters_disappear(text: str) -> None:
    assert normalize(text) == ("stop",)


def test_an_apostrophe_between_a_letter_and_its_mark_does_not_block_composition() -> None:
    assert normalize("a'\u0301") == ("\u00e1",)


def test_a_mark_stranded_at_the_start_of_a_word_is_dropped() -> None:
    assert normalize("STOP.\u0301") == ("stop",)
    assert normalize("stop \u0301now") == ("stop", "now")


def test_non_latin_scripts_keep_their_letters_and_marks() -> None:
    assert normalize("\u0906\u0935\u093e\u091c\u093c") == ("\u0906\u0935\u093e\u091c\u093c",)


def test_digits_of_every_script_are_kept() -> None:
    assert normalize(f"volume {ARABIC_INDIC_FIFTY}") == ("volume", ARABIC_INDIC_FIFTY)


def test_an_utterance_over_the_character_limit_is_refused_before_tokenising() -> None:
    assert normalize("stop" + " " * (MAX_UTTERANCE_CHARS - 4)) == ("stop",)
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


def test_normalising_twice_changes_nothing_for_any_bmp_character() -> None:
    failures = []
    for code in range(0x10000):
        char = chr(code)
        for text in (char, f"a'{char}", f"{char}\u0301", f"x.{char}y"):
            once = tokenize(text)
            if tokenize(" ".join(once)) != once:
                failures.append(hex(code))
                break
    assert failures == []
