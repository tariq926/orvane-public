"""The policy Orvane ships in `config/modes.yaml`: impactful and destructive actions ask first."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from fakes.audit import SOUND

from orvane.glassbox.modes import ModesConfig
from orvane.glassbox.self_audit import Status, audit
from orvane.kernel.risk import RiskTier

SHIPPED = Path(__file__).resolve().parents[3] / "config" / "modes.yaml"


def test_the_default_mode_asks_before_impactful_and_destructive_actions() -> None:
    default = ModesConfig.load(SHIPPED).get("default")

    assert default.allow_tiers == (
        RiskTier.OBSERVE,
        RiskTier.REVERSIBLE,
        RiskTier.IMPACTFUL,
        RiskTier.DESTRUCTIVE,
    )
    assert default.confirm_tiers == (RiskTier.IMPACTFUL, RiskTier.DESTRUCTIVE)


def test_no_shipped_mode_runs_tier_3_unconfirmed_or_lists_tier_4() -> None:
    modes = ModesConfig.load(SHIPPED).modes

    report = audit(replace(SOUND, modes=modes))

    assert next(f.status for f in report.findings if f.check == "policy") is Status.OK
