"""Run one tool after policy and a capability token have approved it."""

from __future__ import annotations

import subprocess  # nosec B404 — catch SubprocessError from fixed-argv adapters; never shell=True.
from dataclasses import dataclass
from typing import Protocol, cast, final

from pydantic import JsonValue

from orvane.action.errors import ExecutionError
from orvane.action.ports import VolumeControl
from orvane.action.registry import ToolRegistry
from orvane.action.types import ToolInvocation, ToolOutcome
from orvane.action.verify import verify


class TokenGate(Protocol):
    """Consumes a capability token that authorizes one invocation."""

    def consume(self, invocation: ToolInvocation, *, principal: str) -> None:
        """Validate and consume the token for `invocation`."""
        ...


@final
@dataclass(slots=True)
class ActionRunner:
    """Executes tools and verifies postconditions."""

    registry: ToolRegistry
    volume: VolumeControl

    async def run(
        self,
        invocation: ToolInvocation,
        *,
        principal: str,
        token_gate: TokenGate | None = None,
    ) -> ToolOutcome:
        """Run `invocation` and return its outcome."""
        if token_gate is not None:
            token_gate.consume(invocation, principal=principal)
        manifest = self.registry.manifest(invocation.tool)
        handler = self.registry.handler(invocation.tool)
        try:
            result, undo = await handler(invocation.args)
        except (OSError, subprocess.SubprocessError) as err:
            # CalledProcessError is SubprocessError, not OSError — voice turns must not crash.
            raise ExecutionError("the operation failed") from err
        verify(invocation.tool, invocation.args, result, volume=self.volume)
        return ToolOutcome(
            manifest=manifest,
            args=invocation.args,
            result=cast(JsonValue, result),
            undo=undo,
        )
