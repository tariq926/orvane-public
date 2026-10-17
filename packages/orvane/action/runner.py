"""Run one tool after policy and a capability token have approved it, then verify it (U5)."""

from __future__ import annotations

import subprocess  # nosec B404 — catch SubprocessError from fixed-argv adapters; never shell=True.
from dataclasses import dataclass
from typing import Protocol, cast, final

from pydantic import JsonValue

from orvane.action.errors import ExecutionError, VerificationError
from orvane.action.registry import ToolRegistry
from orvane.action.types import RunReport, ToolInvocation, ToolOutcome, Unverified, Verified
from orvane.kernel.risk import Reversibility


class TokenGate(Protocol):
    """Consumes a capability token that authorizes one invocation."""

    def consume(self, invocation: ToolInvocation, *, principal: str) -> None:
        """Validate and consume the token for `invocation`."""
        ...


@final
@dataclass(slots=True)
class ActionRunner:
    """Executes tools between their postcondition's preflight and its check."""

    registry: ToolRegistry

    async def run(
        self,
        invocation: ToolInvocation,
        *,
        principal: str,
        token_gate: TokenGate | None = None,
        method: int = 0,
    ) -> RunReport:
        """Preflight, act and verify `invocation`, on the tool's `method`-th way of doing it.

        Args:
            invocation: What to run.
            principal: Who asked.
            token_gate: Consumes the capability token for exactly this invocation.
            method: Which of `ToolRegistry.methods` to run it on: 0 for the tool's first.

        Returns:
            `Verified` when the postcondition held, `Unverified` when the tool ran but its
            effect could not be confirmed. The caller decides whether to roll back.

        Raises:
            TokenError: The capability token does not authorize this invocation.
            ExecutionError: The preflight refused the arguments, or the tool failed; either way
                no success was reported.
        """
        if token_gate is not None:
            token_gate.consume(invocation, principal=principal)
        manifest = self.registry.manifest(invocation.tool)
        way = self.registry.methods(invocation.tool)[method]
        handler = self.registry.handler(invocation.tool) if way is None else way.handler
        check = self.registry.postcondition(invocation.tool) if way is None else way.postcondition
        try:
            pending = await check.prepare(invocation.args)
        except OSError as err:
            raise ExecutionError("the preflight check failed") from err
        try:
            effect = await handler(invocation.args)
        except (OSError, subprocess.SubprocessError) as err:
            # CalledProcessError is SubprocessError, not OSError — voice turns must not crash.
            raise ExecutionError("the operation failed") from err
        outcome = ToolOutcome(
            manifest=manifest,
            args=invocation.args,
            result=cast(JsonValue, effect.result),
            undo=effect.undo,
            commit=effect.commit,
            method=None if way is None else way.name,
        )
        try:
            await pending.confirm(effect.result)
        except VerificationError as err:
            return Unverified(outcome, check=str(err))
        except OSError:
            return Unverified(outcome, check="the postcondition could not be read")
        if manifest.reversibility is Reversibility.DELAYABLE and (
            effect.undo is None or effect.commit is None
        ):
            # Held without a commit it would never finish; without a cancel, never be undone.
            return Unverified(
                outcome, check="a delayable action did not say how to finish or cancel it"
            )
        return Verified(outcome)
