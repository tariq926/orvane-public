"""Property: a projection rebuilt from scratch equals one built incrementally."""

import asyncio
import tempfile
from pathlib import Path

from fakes import FakeClock, StaticMasterKeySource
from hypothesis import given, settings
from hypothesis import strategies as st

from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import NewEvent, SessionId, SubjectId
from orvane.kernel.ledger import Ledger
from orvane.kernel.projections.rebuild import ProjectionRunner
from orvane.kernel.projections.sessions import SessionsProjection

SESSIONS = ["ses_1", "ses_2", "ses_3"]

operations = st.lists(
    st.one_of(
        st.tuples(st.just("append"), st.sampled_from(SESSIONS)),
        st.tuples(st.just("forget"), st.sampled_from(SESSIONS)),
    ),
    max_size=12,
)


def apply_operation(ledger: Ledger, op: str, session: str) -> None:
    if op == "append":
        ledger.append(
            NewEvent(
                session=session,
                actor="user",
                type="chat.message",
                data_class=DataClass.PERSONAL,
                payload=session,
            )
        )
    else:
        ledger.forget_subject(SubjectId(session), session=SessionId("ses_x"), actor="user")


async def incremental_and_rebuilt(ledger: Ledger, ops) -> tuple[list, list]:
    incremental = SessionsProjection()
    runner = ProjectionRunner(ledger, [incremental], page_size=2)
    await runner.rebuild()
    for op, session in ops:
        apply_operation(ledger, op, session)
        await runner.catch_up()

    rebuilt = SessionsProjection()
    await ProjectionRunner(ledger, [rebuilt], page_size=5).rebuild()
    return incremental.summaries(), rebuilt.summaries()


@settings(max_examples=40, deadline=None)
@given(operations)
def test_rebuild_equals_incremental_application(ops):
    with tempfile.TemporaryDirectory() as directory:
        ledger = Ledger(
            Path(directory) / "ledger.db",
            master_keys=StaticMasterKeySource(),
            clock=FakeClock(),
        )
        try:
            incremental, rebuilt = asyncio.run(incremental_and_rebuilt(ledger, ops))
        finally:
            ledger.close()

    assert incremental == rebuilt
