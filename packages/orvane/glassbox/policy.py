"""Policy engine v1: tier rules and the tier 4 blocklist."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import final

from orvane.action.manifest import ToolManifest
from orvane.glassbox.errors import ConfirmationRequiredError, PolicyDeniedError
from orvane.glassbox.modes import ModeDefinition
from orvane.kernel.risk import RiskTier


class PolicyDecision(StrEnum):
    """What the policy engine decided."""

    ALLOW = "allow"
    DENY = "deny"
    CONFIRM = "confirm"


@final
@dataclass(frozen=True, slots=True)
class PolicyEngine:
    """Decides whether an action may proceed under a mode."""

    def evaluate(
        self,
        manifest: ToolManifest,
        mode: ModeDefinition,
        *,
        confirmed: bool,
    ) -> PolicyDecision:
        """Return whether `manifest` may run under `mode`.

        Tier 4 is always denied. Tier 2 and 3 in `mode.confirm_tiers` need `confirmed`.
        """
        tier = manifest.risk
        if tier is RiskTier.FORBIDDEN:
            return PolicyDecision.DENY
        if tier not in mode.allow_tiers:
            return PolicyDecision.DENY
        if tier in mode.confirm_tiers and not confirmed:
            return PolicyDecision.CONFIRM
        return PolicyDecision.ALLOW

    def require_allow(
        self,
        manifest: ToolManifest,
        mode: ModeDefinition,
        *,
        confirmed: bool,
    ) -> None:
        """Raise if the action is not allowed to proceed.

        Raises:
            PolicyDeniedError: If the action is denied.
            ConfirmationRequiredError: If confirmation is required.
        """
        decision = self.evaluate(manifest, mode, confirmed=confirmed)
        if decision is PolicyDecision.DENY:
            raise PolicyDeniedError("the policy engine denied this action")
        if decision is PolicyDecision.CONFIRM:
            raise ConfirmationRequiredError("this action needs confirmation")
