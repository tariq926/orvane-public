"""Per-session summaries: what sessions exist, when they were active, how much is forgotten.

Used to list sessions for replay and forgetting. Derived only from record metadata, so it holds no
payload content.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from orvane.kernel.events import Forgotten, OpenedEvent, SessionId


@dataclass(frozen=True, slots=True)
class SessionSummary:
    """Activity of one session.

    Attributes:
        session: The session id.
        first_ts_us: Timestamp of its first event.
        last_ts_us: Timestamp of its latest event.
        events: Number of events recorded.
        forgotten: How many of them can no longer be read.
    """

    session: SessionId
    first_ts_us: int
    last_ts_us: int
    events: int
    forgotten: int


class SessionsProjection:
    """Summaries of every session in the Ledger."""

    def __init__(self) -> None:
        """Start empty."""
        self._sessions: dict[SessionId, SessionSummary] = {}

    def reset(self) -> None:
        """Forget all summaries."""
        self._sessions = {}

    def apply(self, event: OpenedEvent) -> None:
        """Count `event` towards its session."""
        sealed = event.record.event
        forgotten = 1 if isinstance(event.content, Forgotten) else 0
        current = self._sessions.get(sealed.session)
        if current is None:
            self._sessions[sealed.session] = SessionSummary(
                session=sealed.session,
                first_ts_us=sealed.ts_us,
                last_ts_us=sealed.ts_us,
                events=1,
                forgotten=forgotten,
            )
            return
        self._sessions[sealed.session] = replace(
            current,
            first_ts_us=min(current.first_ts_us, sealed.ts_us),
            last_ts_us=max(current.last_ts_us, sealed.ts_us),
            events=current.events + 1,
            forgotten=current.forgotten + forgotten,
        )

    def summaries(self) -> list[SessionSummary]:
        """Return all sessions, most recently active first."""
        return sorted(self._sessions.values(), key=lambda s: (-s.last_ts_us, s.session))

    def get(self, session: SessionId) -> SessionSummary | None:
        """Return the summary of `session`, or `None` if it has no events."""
        return self._sessions.get(session)
