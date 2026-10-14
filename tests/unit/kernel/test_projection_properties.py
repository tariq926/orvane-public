"""Properties: incremental application equals a rebuild, and forgotten text never survives."""

import asyncio
import tempfile
from pathlib import Path

from fakes import FakeClock, StaticMasterKeySource, freeform_registry
from hypothesis import given, settings
from hypothesis import strategies as st

from orvane.kernel.bus import EventBus
from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import NewEvent, OpenedEvent, Revealed, SessionId, SubjectId
from orvane.kernel.ledger import Ledger
from orvane.kernel.projections.rebuild import ProjectionRunner, View
from orvane.kernel.projections.sessions import SessionsProjection

SESSIONS = ["ses_1", "ses_2", "ses_3"]

operations = st.lists(
    st.one_of(
        st.tuples(st.just("append"), st.sampled_from(SESSIONS)),
        st.tuples(st.just("forget"), st.sampled_from(SESSIONS)),
    ),
    max_size=12,
)


class Texts:
    """Holds every revealed payload, keyed by sequence number."""

    def __init__(self) -> None:
        self.by_seq: dict[int, str] = {}

    def apply(self, event: OpenedEvent) -> None:
        if isinstance(event.content, Revealed) and isinstance(event.content.payload, str):
            self.by_seq[event.record.seq] = event.content.payload


def apply_operation(ledger: Ledger, op: str, session: str, counter: list[int]) -> None:
    if op == "append":
        counter[0] += 1
        ledger.append(
            NewEvent(
                session=session,
                actor="user",
                type="chat.message",
                data_class=DataClass.PERSONAL,
                payload=f"{session}#{counter[0]}",
            )
        )
    else:
        ledger.forget_subject(SubjectId(session), session=SessionId("ses_x"), actor="user")


def expected_texts(ops) -> set[str]:
    """Texts still readable after `ops`: appended after their session's last forget."""
    alive: set[str] = set()
    counter = 0
    for op, session in ops:
        if op == "append":
            counter += 1
            alive.add(f"{session}#{counter}")
        else:
            alive = {text for text in alive if not text.startswith(f"{session}#")}
    return alive


async def followed_and_rebuilt(ledger: Ledger, ops):
    bus = EventBus(ledger)
    sessions, texts = View(SessionsProjection), View(Texts)
    runner = ProjectionRunner(ledger, [sessions, texts], page_size=2)
    follower = runner.start_following(bus)
    counter = [0]
    for op, session in ops:
        await asyncio.to_thread(apply_operation, ledger, op, session, counter)
    await runner.wait_until_applied(await asyncio.to_thread(ledger.head_seq))
    bus.close()
    await follower

    rebuilt_sessions, rebuilt_texts = View(SessionsProjection), View(Texts)
    await ProjectionRunner(ledger, [rebuilt_sessions, rebuilt_texts], page_size=5).rebuild()
    return (
        (sessions.current.summaries(), texts.current.by_seq),
        (rebuilt_sessions.current.summaries(), rebuilt_texts.current.by_seq),
    )


@settings(max_examples=40, deadline=None)
@given(operations)
def test_following_equals_rebuilding_and_keeps_no_forgotten_text(ops):
    with tempfile.TemporaryDirectory() as directory:
        ledger = Ledger(
            Path(directory) / "ledger.db",
            master_keys=StaticMasterKeySource(),
            clock=FakeClock(),
            registry=freeform_registry(),
        )
        try:
            followed, rebuilt = asyncio.run(followed_and_rebuilt(ledger, ops))
        finally:
            ledger.close()

    assert followed == rebuilt
    assert set(followed[1].values()) == expected_texts(ops)
