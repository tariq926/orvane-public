"""Untrusted values never act without the user: the flow policy, end to end (U7, invariant 2)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes.actions import Phase1Ports
from fakes.daemon import open_daemon_services

from orvane.action.types import ToolInvocation
from orvane.cognition.backend import StreamChunk
from orvane.cognition.messages import ToolCall
from orvane.glassbox.approvals import Approver
from orvane.glassbox.errors import ConfirmationRequiredError, FlowDeniedError
from orvane.glassbox.flow_policy import shipped_flow_policy
from orvane.glassbox.handles import HandleStore
from orvane.glassbox.interpreter import interpret
from orvane.kernel.ledger import Ledger
from orvane.kernel.taint import Provenance, Source
from orvane_daemon.utterance import Denied, handle_utterance

WEB = frozenset({Source.WEB})
POLICY = shipped_flow_policy()


def _store() -> HandleStore:
    store = HandleStore()
    store.put("firefox", sources=WEB, label="an app name from a web page")
    store.put("thesis.pdf", sources=WEB, label="a file name from a web page")
    return store


async def test_an_untrusted_app_name_waits_for_the_user_and_says_where_it_came_from(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    ports = Phase1Ports(home=tmp_path)
    gateway = ports.gateway(action_ledger)
    invocation = interpret(
        "apps.open", {"app_id": "$h1"}, store=_store(), registry=gateway.registry, policy=POLICY
    )

    with pytest.raises(ConfirmationRequiredError) as caught:
        await gateway.execute(invocation, principal="user:voice")

    card = caught.value.card
    assert card is not None
    assert "comes from a web page, not from you" in card.consequence
    assert ports.apps.launched == []
    await gateway.approve(card.approval, approver=Approver.TYPED, principal="user:local")
    assert ports.apps.launched == ["firefox"]


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("files.delete", {"path": "$h2"}),
        ("files.move", {"source": "$h2", "destination": "elsewhere.pdf"}),
        ("files.move", {"source": "notes.txt", "destination": "$h2"}),
        ("files.create_folder", {"path": "$h2"}),
    ],
)
def test_an_untrusted_value_never_becomes_a_path(
    tmp_path: Path, tool: str, args: dict[str, str]
) -> None:
    registry = Phase1Ports(home=tmp_path).registry()

    with pytest.raises(FlowDeniedError):
        interpret(tool, dict(args), store=_store(), registry=registry, policy=POLICY)


async def test_the_gateway_refuses_untrusted_paths_even_if_the_interpreter_were_bypassed(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    (tmp_path / "thesis.pdf").write_bytes(b"years of work")
    gateway = Phase1Ports(home=tmp_path).gateway(action_ledger)
    smuggled = ToolInvocation(
        "files.delete",
        {"path": "thesis.pdf"},
        provenance=(Provenance("path", WEB, confirm=False),),
    )

    with pytest.raises(FlowDeniedError):
        await gateway.execute(smuggled, principal="user:local")

    assert (tmp_path / "thesis.pdf").read_bytes() == b"years of work"


async def test_an_invented_handle_from_a_hijacked_model_is_refused(tmp_path: Path) -> None:
    call = ToolCall(name="files.delete", arguments={"path": "$h1"})
    daemon = open_daemon_services(tmp_path, StreamChunk("", (call,)))
    (daemon.home / "thesis.pdf").write_bytes(b"years of work")
    try:
        outcome = await handle_utterance(daemon.services, "tidy up", principal="user:voice")
    finally:
        daemon.close()

    assert outcome == Denied("UnknownHandleError")
    assert (daemon.home / "thesis.pdf").read_bytes() == b"years of work"


async def test_an_untrusted_note_body_is_written_without_asking_since_tier_1_allows_it(
    tmp_path: Path, action_ledger: Ledger
) -> None:
    store = HandleStore()
    store.put("A summary written under a page's influence.", sources=WEB, label="summary")
    gateway = Phase1Ports(home=tmp_path).gateway(action_ledger)
    invocation = interpret(
        "notes.create",
        {"title": "Web summary", "body": "$h1"},
        store=store,
        registry=gateway.registry,
        policy=POLICY,
    )

    outcome = await gateway.execute(invocation, principal="user:local")

    assert outcome.manifest.id == "notes.create"
