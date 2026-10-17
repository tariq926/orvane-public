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

from collections.abc import Mapping

from pydantic import JsonValue

from orvane.action.errors import UnknownToolError
from orvane.action.manifest import ToolManifest
from orvane.action.registry import ToolRegistry
from orvane.action.types import ToolInvocation
from orvane.glassbox.errors import FlowDeniedError, HandleInterpolationError
from orvane.glassbox.flow_policy import Flow, FlowPolicy
from orvane.glassbox.handles import HandleStore, is_handle, mentions_handle
from orvane.kernel.taint import Provenance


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
    resolved: dict[str, JsonValue] = {}
    provenance: list[Provenance] = []
    manifest = _manifest(registry, tool)
    for name, value in arguments.items():
        if not is_handle(value):
            _refuse_embedded(value)
            resolved[name] = value
            continue
        handled = store.resolve(value)
        sink = None if manifest is None else manifest.arguments.get(name)
        if manifest is None or sink is None:
            raise FlowDeniedError(tool, name, sink, handled.sources)
        flow = policy.decide(sink, handled.sources, risk=manifest.risk)
        if flow is Flow.DENY:
            raise FlowDeniedError(tool, name, sink, handled.sources)
        resolved[name] = handled.value
        provenance.append(Provenance(name, handled.sources, confirm=flow is Flow.CONFIRM))
    return ToolInvocation(tool, resolved, provenance=tuple(provenance))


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
