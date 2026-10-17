"""Only the passages that matter reach the quarantine, since a CPU model reads slowly (4.3)."""

from __future__ import annotations

from orvane.online.passages import MAX_READ_CHARS, select_passages

PAGE = "\n".join(
    [
        "Nairobi",
        "Nairobi is the capital and largest city of Kenya.",
        "The city lies in the south of the country, at 1,795 metres.",
        *[f"History paragraph {n} about colonial railways and trade." for n in range(40)],
        "The population of Nairobi was 4.4 million in the 2019 census.",
        *[f"Culture paragraph {n} about music, food and festivals." for n in range(40)],
        "The metropolitan population is estimated at 10 million.",
    ]
)


def test_a_question_keeps_the_title_and_the_passages_that_answer_it() -> None:
    chosen = select_passages(PAGE, "What is the population of Nairobi?")

    lines = chosen.splitlines()
    assert lines[0] == "Nairobi"
    assert "The population of Nairobi was 4.4 million in the 2019 census." in lines
    assert "The metropolitan population is estimated at 10 million." in lines
    assert len(chosen) <= MAX_READ_CHARS


def test_chosen_passages_keep_the_page_order() -> None:
    chosen = select_passages(PAGE, "population census metropolitan").splitlines()

    assert chosen.index("The population of Nairobi was 4.4 million in the 2019 census.") < (
        chosen.index("The metropolitan population is estimated at 10 million.")
    )


def test_a_summary_reads_the_opening_of_the_page() -> None:
    chosen = select_passages(PAGE, None)

    assert chosen.startswith("Nairobi\nNairobi is the capital and largest city of Kenya.")
    assert len(chosen) <= MAX_READ_CHARS


def test_a_question_the_page_never_mentions_falls_back_to_the_opening() -> None:
    assert select_passages(PAGE, "Who won the 1966 World Cup?") == select_passages(PAGE, None)


def test_a_short_page_is_kept_whole() -> None:
    assert select_passages("Example Domain\nFor documentation.", "what is it for") == (
        "Example Domain\nFor documentation."
    )


def test_one_huge_line_is_cut_to_the_budget() -> None:
    assert len(select_passages("x" * 50_000, None)) == MAX_READ_CHARS


def test_words_from_a_url_do_not_steer_the_choice() -> None:
    chosen = select_passages(PAGE, "Read https://en.wikipedia.org/wiki/Nairobi, population?")

    assert "The population of Nairobi was 4.4 million in the 2019 census." in chosen
