"""The plan interpreter: turns a planner's tool call into an invocation, applying the flow policy.

The planner names untrusted values only by handle (U7, ADR 0029). For each argument of its call:

- a value that is exactly one handle resolves to that handle's value, and its sources travel with
  it as `Provenance`;
- a handle mixed into a longer string, or nested in a list or object, is refused: a value is
  either trusted or one handle, never a blend whose source the user could not be shown;
- anything else is the planner's own literal, and trusted, since the planner has seen only
  trusted text and Orvane's handle labels.

Each untrusted argument then meets the flow policy at its declared sink. A denied flow raises
before anything is asked or done; one that needs confirmation is marked, and the gateway opens an
approval card that says where the value came from.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

from pydantic import JsonValue

from orvane.action.errors import UnknownToolError
from orvane.action.manifest import ToolManifest
from orvane.action.registry import ToolRegistry
from orvane.action.types import ToolInvocation
from orvane.common.display import displayable
from orvane.glassbox.errors import FlowDeniedError, HandleInterpolationError, UnknownHandleError
from orvane.glassbox.flow_policy import Flow, FlowPolicy
from orvane.glassbox.handles import HANDLE_REFERENCE, HandleStore, is_handle, mentions_handle
from orvane.kernel.risk import RiskTier
from orvane.kernel.taint import Provenance, Sink


def interpret(
    tool: str,
    arguments: Mapping[str, JsonValue],
    *,
    store: HandleStore,
    registry: ToolRegistry,
    policy: FlowPolicy,
) -> ToolInvocation:
    """Resolve the handles in a planner's call to `tool` and check where each value may go.

    Returns:
        The invocation with handles resolved and their provenance attached. A tool the
        registry does not know is passed on unchanged when no argument is a handle, so the
        gateway refuses it as it refuses any unknown tool.

    Raises:
        UnknownHandleError: An argument names a handle this request was not given.
        HandleInterpolationError: A handle is mixed into a longer value or nested.
        FlowDeniedError: An untrusted value is going where the flow policy refuses it.
    """
    manifest = _manifest(registry, tool)
    sinks = None if manifest is None else manifest.arguments
    risk = RiskTier.OBSERVE if manifest is None else manifest.risk
    resolved, provenance = _resolve(tool, arguments, sinks, risk, store=store, policy=policy)
    return ToolInvocation(tool, resolved, provenance=provenance)


def interpret_operation(
    operation: str,
    arguments: Mapping[str, JsonValue],
    *,
    sinks: Mapping[str, Sink],
    store: HandleStore,
    policy: FlowPolicy,
) -> dict[str, JsonValue]:
    """Resolve a planner operation that is not a registry tool, such as reading a web page.

    Operations change nothing on this computer (they are tier 0), but their arguments meet the
    flow policy all the same. They cannot ask the user yet, so a flow that would need
    confirmation is refused.

    Raises:
        UnknownHandleError, HandleInterpolationError: As `interpret`.
        FlowDeniedError: An untrusted value is going where it is refused or needs a yes.
    """
    resolved, provenance = _resolve(
        operation, arguments, sinks, RiskTier.OBSERVE, store=store, policy=policy
    )
    for item in provenance:
        if item.confirm:
            raise FlowDeniedError(operation, item.argument, sinks.get(item.argument), item.sources)
    return resolved


def _resolve(  # noqa: PLR0913 - a call, where its arguments go, and the request's handles
    name: str,
    arguments: Mapping[str, JsonValue],
    sinks: Mapping[str, Sink] | None,
    risk: RiskTier,
    *,
    store: HandleStore,
    policy: FlowPolicy,
) -> tuple[dict[str, JsonValue], tuple[Provenance, ...]]:
    resolved: dict[str, JsonValue] = {}
    provenance: list[Provenance] = []
    for argument, value in arguments.items():
        if not is_handle(value):
            _refuse_embedded(value)
            resolved[argument] = value
            continue
        handled = store.resolve(value)
        sink = None if sinks is None else sinks.get(argument)
        if sink is None:
            raise FlowDeniedError(name, argument, sink, handled.sources)
        flow = policy.decide(sink, handled.sources, risk=risk)
        if flow is Flow.DENY:
            raise FlowDeniedError(name, argument, sink, handled.sources)
        resolved[argument] = handled.value
        provenance.append(Provenance(argument, handled.sources, confirm=flow is Flow.CONFIRM))
    return resolved, tuple(provenance)


def _manifest(registry: ToolRegistry, tool: str) -> ToolManifest | None:
    try:
        return registry.manifest(tool)
    except UnknownToolError:
        return None


def _refuse_embedded(value: JsonValue) -> None:
    """Refuse a value that carries a handle anywhere but as the whole value.

    Raises:
        HandleInterpolationError: It does.
    """
    if isinstance(value, str):
        if mentions_handle(value):
            raise HandleInterpolationError("a handle must be a whole argument")
        return
    if isinstance(value, list):
        for item in value:
            if is_handle(item):
                raise HandleInterpolationError("a handle cannot be nested in a list")
            _refuse_embedded(item)
    elif isinstance(value, dict):
        for item in value.values():
            if is_handle(item):
                raise HandleInterpolationError("a handle cannot be nested in an object")
            _refuse_embedded(item)


UNAVAILABLE: Final = "[unavailable]"


def render_reply(text: str, *, store: HandleStore, policy: FlowPolicy) -> str:
    """Show a planner's reply to the user, with each handle it names replaced by its value.

    Values go to the display and speech sinks, so the flow policy must allow both; each is made
    safe to show and followed by where it was found. A handle this request was not given shows
    as `UNAVAILABLE`. The planner wrote `text` without ever seeing a value.

    Raises:
        FlowDeniedError: The flow policy does not let a value be shown or said.
    """

    def value_of(match: re.Match[str]) -> str:
        try:
            handled = store.resolve(match.group(0))
        except UnknownHandleError:
            return UNAVAILABLE
        for sink in (Sink.DISPLAY, Sink.SPEECH):
            if policy.decide(sink, handled.sources, risk=RiskTier.OBSERVE) is not Flow.ALLOW:
                raise FlowDeniedError("reply", match.group(0), sink, handled.sources)
        shown = displayable(str(handled.value))
        return shown if handled.origin is None else f"{shown} (from {displayable(handled.origin)})"

    return HANDLE_REFERENCE.sub(value_of, text)
