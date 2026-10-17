"""The planner's prompt keeps a fixed prefix, so the model runtime can reuse its cache."""

from __future__ import annotations

from datetime import UTC, datetime

from orvane_daemon.planner import system_context_message, user_turn


def test_the_system_message_never_changes_with_the_clock() -> None:
    assert system_context_message(web=True) == system_context_message(web=True)
    assert "202" not in system_context_message(web=True)


def test_the_clock_reaches_the_model_after_the_fixed_prefix() -> None:
    now = datetime(2026, 10, 17, 22, 5, 9, tzinfo=UTC)

    turn = user_turn("what time is it?", now=now)

    assert turn.endswith("what time is it?")
    assert now.astimezone().strftime("%A, %Y-%m-%d %H:%M") in turn


def test_the_clock_is_given_to_the_minute_only() -> None:
    a = user_turn("x", now=datetime(2026, 10, 17, 22, 5, 1, tzinfo=UTC))
    b = user_turn("x", now=datetime(2026, 10, 17, 22, 5, 59, tzinfo=UTC))

    assert a == b
