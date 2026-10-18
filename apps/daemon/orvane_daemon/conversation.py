"""Short-term conversation memory: the recent exchanges of one session, for follow-ups (U7-safe).

The planner plans each request afresh, so "why are they shutting down?" means nothing without
the turn before it. `Conversation` keeps the last few exchanges of the current session, and the
planner is shown them before the new request.

What is remembered is trusted by construction, because the planner is privileged and untrusted
content may reach it only as handles (blueprint U7):

- `said` is the user's own words;
- `did` is Orvane's own account of the turn, written by Orvane in the third person from its
  plan and outcomes: the planner's reply as the planner wrote it (with handles named by their
  labels, never filled in), what it looked up and that the user was shown the answer, or which
  tool ran and how it ended. Nothing a web page, a search result or another untrusted source
  said is ever copied in.

The planner is given them as a record inside the new request (`planner.user_turn`), not as its
own earlier messages, so it reads them as context rather than as lines to repeat.

It lives only in memory: a quiet spell (`IDLE_RESET`), a new session, forgetting the session,
or a restart starts a fresh conversation. The Ledger keeps the record; this is only context.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final, final

from orvane.kernel.events import SessionId

MAX_EXCHANGES: Final = 8
"""Enough for a topic to carry through a few follow-ups, small enough to keep requests quick."""
MAX_SAID_CHARS: Final = 600
MAX_DID_CHARS: Final = 400
IDLE_RESET: Final = timedelta(minutes=15)
"""After this long without a turn, a new request starts a new conversation."""
_ELLIPSIS: Final = "…"


@final
@dataclass(frozen=True, slots=True)
class Exchange:
    """One finished turn: what the user said, and Orvane's own account of what it did."""

    said: str = field(repr=False)
    did: str = field(repr=False)
    at: datetime


@final
class Conversation:
    """The recent exchanges of the current session; see the module docstring for what is kept."""

    def __init__(
        self,
        clock: Callable[[], datetime],
        *,
        max_exchanges: int = MAX_EXCHANGES,
        idle_reset: timedelta = IDLE_RESET,
    ) -> None:
        """Start empty.

        Args:
            clock: The wall clock (timezone-aware), injected so tests control time.
            max_exchanges: How many recent exchanges are kept; older ones are dropped.
            idle_reset: How long without a turn ends the conversation.
        """
        self._clock = clock
        self._idle_reset = idle_reset
        self._session: SessionId | None = None
        self._exchanges: deque[Exchange] = deque(maxlen=max_exchanges)

    def __repr__(self) -> str:
        """Say how much is remembered, never what."""
        return f"Conversation(exchanges={len(self._exchanges)})"

    def recall(self, session: SessionId) -> tuple[Exchange, ...]:
        """The exchanges to show the planner for a new request in `session`, oldest first.

        A different session, or a quiet spell since the last exchange, starts afresh.
        """
        self._current(session)
        return tuple(self._exchanges)

    def remember(self, session: SessionId, *, said: str, did: str) -> None:
        """Add a finished turn of `session`; both texts must be trusted (see the module)."""
        self._current(session)
        self._exchanges.append(
            Exchange(_cut(said, MAX_SAID_CHARS), _cut(did, MAX_DID_CHARS), self._clock())
        )

    def forget(self, session: SessionId) -> None:
        """Drop everything remembered of `session` (its Ledger keys were shredded)."""
        if self._session == session:
            self._exchanges.clear()

    def _current(self, session: SessionId) -> None:
        """Start afresh if `session` is not the remembered one or the conversation went quiet."""
        stale = bool(self._exchanges) and self._clock() - self._exchanges[-1].at > self._idle_reset
        if session != self._session or stale:
            self._session = session
            self._exchanges.clear()


def _cut(text: str, limit: int) -> str:
    stripped = text.strip()
    if len(stripped) <= limit:
        return stripped
    return stripped[: limit - len(_ELLIPSIS)].rstrip() + _ELLIPSIS
