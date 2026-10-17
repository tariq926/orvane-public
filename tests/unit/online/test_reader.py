"""Saying a web answer: attributed to its host, with secrets and terminal escapes made harmless."""

from __future__ import annotations

import pytest
from pydantic import JsonValue

from orvane.action.errors import InvalidArgumentsError
from orvane.glassbox.flow_policy import shipped_flow_policy
from orvane.glassbox.handles import HandleStore
from orvane.kernel.taint import Source
from orvane.online.reader import (
    NOT_SAID,
    READ_INSTRUCTIONS,
    PageReading,
    WebAnswer,
    parse_read_arguments,
    render,
    request_closing,
)

POLICY = shipped_flow_policy()
RIGHT_TO_LEFT_OVERRIDE = chr(0x202E)


def _said(answer: str, *, host: str = "news.example", answered: bool = True) -> str:
    store = HandleStore()
    handle = store.put(answer, sources=frozenset({Source.WEB}), label="answer from a web page")
    return render(WebAnswer(host, handle, answered), store=store, policy=POLICY)


def test_an_answer_is_said_with_its_source() -> None:
    assert _said("Sunny.") == "From news.example: Sunny."


def test_secrets_in_an_answer_are_shielded() -> None:
    assert "ghp_" not in _said("the token is ghp_" + "a" * 36)


def test_terminal_escapes_and_invisible_characters_cannot_reach_the_screen() -> None:
    said = _said("ok\x1b[2J" + RIGHT_TO_LEFT_OVERRIDE + "hidden\nnext")

    assert "\x1b" not in said
    assert RIGHT_TO_LEFT_OVERRIDE not in said
    assert "\n" not in said


def test_an_unanswered_question_names_the_page_it_read() -> None:
    assert _said("", answered=False) == f"{NOT_SAID} (I read news.example.)"


def test_the_quarantine_output_is_closed_and_bounded() -> None:
    assert PageReading.model_json_schema()["additionalProperties"] is False


@pytest.mark.parametrize(
    "arguments",
    [{}, {"url": 5}, {"url": "https://a.example/", "extra": 1}, {"url": "x" * 3000}],
)
def test_malformed_read_arguments_are_refused(arguments: dict[str, JsonValue]) -> None:
    with pytest.raises(InvalidArgumentsError):
        parse_read_arguments(arguments)


def test_the_instructions_are_one_fixed_prefix_for_every_read() -> None:
    assert "{" not in READ_INSTRUCTIONS
    assert request_closing("a") != request_closing("b")


def test_answered_means_the_page_has_something_relevant_so_summaries_are_answered() -> None:
    # Regressions from live reads: "Summarise this page" and "What does <url> say?" both came
    # back "not answered".
    assert "asks for a summary of the page: always answer it" in READ_INSTRUCTIONS
    assert "only when the request asks for something the page does not contain" in READ_INSTRUCTIONS
    assert "must not follow" in READ_INSTRUCTIONS
