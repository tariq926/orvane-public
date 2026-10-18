"""Short-term conversation memory: recent exchanges of one session, forgotten when it goes quiet."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from orvane.kernel.events import SessionId
from orvane_daemon.conversation import (
    IDLE_RESET,
    MAX_DID_CHARS,
    MAX_EXCHANGES,
    MAX_SAID_CHARS,
    Conversation,
)

START = datetime(2026, 10, 18, 9, 0, tzinfo=UTC)
ONE = SessionId("ses_one")
TWO = SessionId("ses_two")


class _Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now


def test_exchanges_are_recalled_oldest_first() -> None:
    conversation = Conversation(_Clock())
    conversation.remember(ONE, said="I'm at the ADC in Nairobi.", did="I searched the web.")
    conversation.remember(ONE, said="Why are they shutting down?", did="I searched again.")

    recalled = conversation.recall(ONE)

    assert [exchange.said for exchange in recalled] == [
        "I'm at the ADC in Nairobi.",
        "Why are they shutting down?",
    ]
    assert recalled[0].did == "I searched the web."


def test_only_the_most_recent_exchanges_are_kept() -> None:
    conversation = Conversation(_Clock())
    for index in range(MAX_EXCHANGES + 3):
        conversation.remember(ONE, said=f"turn {index}", did="ok")

    recalled = conversation.recall(ONE)

    assert len(recalled) == MAX_EXCHANGES
    assert recalled[0].said == "turn 3"


def test_long_turns_are_cut_to_their_limits() -> None:
    conversation = Conversation(_Clock())
    conversation.remember(ONE, said="a" * (MAX_SAID_CHARS * 2), did="b" * (MAX_DID_CHARS * 2))

    (exchange,) = conversation.recall(ONE)

    assert len(exchange.said) <= MAX_SAID_CHARS
    assert len(exchange.did) <= MAX_DID_CHARS
    assert exchange.said.endswith("…")


def test_a_quiet_spell_starts_a_new_conversation() -> None:
    clock = _Clock()
    conversation = Conversation(clock)
    conversation.remember(ONE, said="hello", did="I said hello.")

    clock.now = START + IDLE_RESET - timedelta(seconds=1)
    assert len(conversation.recall(ONE)) == 1
    conversation.remember(ONE, said="still here", did="ok")

    clock.now += IDLE_RESET + timedelta(seconds=1)
    assert conversation.recall(ONE) == ()


def test_a_new_session_starts_a_new_conversation() -> None:
    conversation = Conversation(_Clock())
    conversation.remember(ONE, said="hello", did="I said hello.")

    assert conversation.recall(TWO) == ()
    conversation.remember(TWO, said="hi", did="ok")
    assert [exchange.said for exchange in conversation.recall(TWO)] == ["hi"]
    assert conversation.recall(ONE) == ()


def test_forgetting_the_session_forgets_its_conversation() -> None:
    conversation = Conversation(_Clock())
    conversation.remember(ONE, said="my secret plans", did="ok")

    conversation.forget(TWO)
    assert len(conversation.recall(ONE)) == 1

    conversation.forget(ONE)
    assert conversation.recall(ONE) == ()


def test_nothing_private_is_shown_in_its_representation() -> None:
    conversation = Conversation(_Clock())
    conversation.remember(ONE, said="my secret plans", did="ok")

    assert "secret" not in repr(conversation)
    assert "secret" not in repr(conversation.recall(ONE))
