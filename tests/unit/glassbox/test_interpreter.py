"""The plan interpreter: handles become values only where the flow policy lets them (U7)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes.actions import Phase1Ports
from pydantic import JsonValue

from orvane.action.registry import ToolRegistry
from orvane.glassbox.errors import FlowDeniedError, HandleInterpolationError, UnknownHandleError
from orvane.glassbox.flow_policy import shipped_flow_policy
from orvane.glassbox.handles import HandleStore
from orvane.glassbox.interpreter import interpret, render_reply
from orvane.kernel.taint import Provenance, Sink, Source

POLICY = shipped_flow_policy()
WEB = frozenset({Source.WEB})


@pytest.fixture
def registry(tmp_path: Path) -> ToolRegistry:
    return Phase1Ports(home=tmp_path).registry()


@pytest.fixture
def store() -> HandleStore:
    store = HandleStore()
    store.put("Payload: rm -rf ~", sources=WEB, label="a web page title")
    store.put(30, sources=WEB, label="a number from a web page")
    return store


def test_the_planners_own_values_are_trusted(registry: ToolRegistry, store: HandleStore) -> None:
    invocation = interpret(
        "files.move",
        {"source": "a.txt", "destination": "b.txt"},
        store=store,
        registry=registry,
        policy=POLICY,
    )

    assert invocation.args == {"source": "a.txt", "destination": "b.txt"}
    assert invocation.provenance == ()


def test_a_handle_into_an_allowed_sink_resolves_to_its_value(
    registry: ToolRegistry, store: HandleStore
) -> None:
    invocation = interpret(
        "notes.create",
        {"title": "From the web", "body": "$h1"},
        store=store,
        registry=registry,
        policy=POLICY,
    )

    assert invocation.args == {"title": "From the web", "body": "Payload: rm -rf ~"}
    assert invocation.provenance == (Provenance("body", WEB, confirm=False),)


def test_a_handle_into_a_confirmed_sink_carries_its_provenance(
    registry: ToolRegistry, store: HandleStore
) -> None:
    invocation = interpret(
        "system.type_text", {"text": "$h1"}, store=store, registry=registry, policy=POLICY
    )

    assert invocation.args == {"text": "Payload: rm -rf ~"}
    assert invocation.provenance == (Provenance("text", WEB, confirm=True),)
    assert not invocation.confirmed


@pytest.mark.parametrize(
    ("tool", "args", "argument"),
    [
        ("files.delete", {"path": "$h1"}, "path"),
        ("files.move", {"source": "a.txt", "destination": "$h1"}, "destination"),
        ("files.create_folder", {"path": "$h1"}, "path"),
    ],
)
def test_a_handle_never_becomes_a_path(
    registry: ToolRegistry, store: HandleStore, tool: str, args: dict[str, JsonValue], argument: str
) -> None:
    with pytest.raises(FlowDeniedError) as caught:
        interpret(tool, args, store=store, registry=registry, policy=POLICY)

    assert (caught.value.tool, caught.value.argument) == (tool, argument)
    assert caught.value.sink is Sink.PATH
    assert caught.value.sources == WEB
    assert "rm -rf" not in str(caught.value)


@pytest.mark.parametrize(
    "value",
    ["notes about $h1", "$h1$h2", ["$h1"], {"nested": "$h1"}, "prefix $h3"],
)
def test_a_handle_mixed_into_another_value_is_refused(
    registry: ToolRegistry, store: HandleStore, value: JsonValue
) -> None:
    with pytest.raises(HandleInterpolationError):
        interpret(
            "notes.create",
            {"title": "t", "body": value},
            store=store,
            registry=registry,
            policy=POLICY,
        )


def test_a_handle_the_planner_was_never_given_is_refused(
    registry: ToolRegistry, store: HandleStore
) -> None:
    with pytest.raises(UnknownHandleError):
        interpret(
            "notes.create",
            {"title": "t", "body": "$h9"},
            store=store,
            registry=registry,
            policy=POLICY,
        )


def test_a_handle_into_an_undeclared_argument_is_refused(
    registry: ToolRegistry, store: HandleStore
) -> None:
    with pytest.raises(FlowDeniedError):
        interpret(
            "notes.create",
            {"title": "t", "body": "b", "extra": "$h1"},
            store=store,
            registry=registry,
            policy=POLICY,
        )


def test_a_handle_given_to_an_unknown_tool_is_refused(
    registry: ToolRegistry, store: HandleStore
) -> None:
    with pytest.raises(FlowDeniedError):
        interpret("shell.run", {"cmd": "$h1"}, store=store, registry=registry, policy=POLICY)


def test_an_unknown_tool_with_only_trusted_values_is_left_to_the_gateway(
    registry: ToolRegistry, store: HandleStore
) -> None:
    invocation = interpret(
        "shell.run", {"cmd": "ls"}, store=store, registry=registry, policy=POLICY
    )

    assert invocation.tool == "shell.run"
    assert invocation.provenance == ()


def test_a_reply_shows_handle_values_with_where_they_came_from() -> None:
    store = HandleStore()
    store.put(
        "Rain this afternoon.", sources=WEB, label="answer from a web page", origin="news.example"
    )

    said = render_reply("Here is the forecast: $h1 Stay dry.", store=store, policy=POLICY)

    assert said == "Here is the forecast: Rain this afternoon. (from news.example) Stay dry."


def test_a_reply_never_shows_a_handle_it_was_not_given() -> None:
    assert render_reply("See $h4.", store=HandleStore(), policy=POLICY) == "See [unavailable]."


def test_a_handle_value_is_made_safe_to_show() -> None:
    store = HandleStore()
    store.put("ok\x1b[2Jtoken ghp_" + "a" * 36, sources=WEB, label="answer from a web page")

    said = render_reply("$h1", store=store, policy=POLICY)

    assert "\x1b" not in said and "ghp_" not in said


def test_a_reply_without_handles_is_unchanged() -> None:
    assert render_reply("Done, $5 saved.", store=HandleStore(), policy=POLICY) == "Done, $5 saved."
