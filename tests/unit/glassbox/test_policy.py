"""Policy engine v1: tiers, confirmation and the tier-4 blocklist."""

import pytest

from orvane.action.manifest import ToolManifest
from orvane.action.spend import SpendDeclaration, SpendKind
from orvane.glassbox.errors import ConfirmationRequiredError, PolicyDeniedError
from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.policy import PolicyDecision, PolicyEngine
from orvane.kernel.risk import Reversibility, RiskTier


def _manifest(*, risk: RiskTier, reversibility: Reversibility) -> ToolManifest:
    return ToolManifest(
        id="test.tool",
        description="test",
        risk=risk,
        reversibility=reversibility,
        postcondition="test postcondition",
        spend=SpendDeclaration(kind=SpendKind.NONE),
        arguments={},
    )


def test_tier_four_is_always_denied() -> None:
    manifest = _manifest(risk=RiskTier.FORBIDDEN, reversibility=Reversibility.IRREVERSIBLE)
    mode = ModeDefinition(allow_tiers=tuple(RiskTier))
    assert PolicyEngine().evaluate(manifest, mode, confirmed=True) is PolicyDecision.DENY


def test_tier_two_needs_confirmation_in_dev_mode() -> None:
    manifest = _manifest(risk=RiskTier.IMPACTFUL, reversibility=Reversibility.COMPENSABLE)
    mode = ModeDefinition(
        allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.IMPACTFUL),
        confirm_tiers=(RiskTier.IMPACTFUL,),
    )
    engine = PolicyEngine()
    assert engine.evaluate(manifest, mode, confirmed=False) is PolicyDecision.CONFIRM
    with pytest.raises(ConfirmationRequiredError):
        engine.require_allow(manifest, mode, confirmed=False)
    engine.require_allow(manifest, mode, confirmed=True)


def test_tier_not_in_mode_is_denied() -> None:
    manifest = _manifest(risk=RiskTier.IMPACTFUL, reversibility=Reversibility.COMPENSABLE)
    mode = ModeDefinition(allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE))
    with pytest.raises(PolicyDeniedError):
        PolicyEngine().require_allow(manifest, mode, confirmed=True)
