"""Risk tiers, reversibility classes and the safety declaration every tool makes (blueprint U19)."""

import itertools

import pytest
from pydantic import ValidationError

from orvane.kernel.risk import UNDECLARED_ACTION_SAFETY, ActionSafety, Reversibility, RiskTier

CONSISTENT = {
    RiskTier.OBSERVE: {Reversibility.REVERSIBLE},
    RiskTier.REVERSIBLE: {Reversibility.REVERSIBLE, Reversibility.COMPENSABLE},
    RiskTier.IMPACTFUL: set(Reversibility),
    RiskTier.DESTRUCTIVE: set(Reversibility),
    RiskTier.FORBIDDEN: set(Reversibility),
}


def test_tiers_are_ordered_from_observe_to_forbidden():
    assert [int(tier) for tier in RiskTier] == [0, 1, 2, 3, 4]
    assert RiskTier.OBSERVE < RiskTier.REVERSIBLE < RiskTier.IMPACTFUL
    assert RiskTier.IMPACTFUL < RiskTier.DESTRUCTIVE < RiskTier.FORBIDDEN


def test_reversibility_classes_use_the_blueprint_codes():
    assert [r.value for r in Reversibility] == ["R0", "R1", "R2", "R3"]


@pytest.mark.parametrize(
    ("risk", "reversibility"), list(itertools.product(RiskTier, Reversibility))
)
def test_only_declarations_consistent_with_the_tier_definitions_are_accepted(risk, reversibility):
    if reversibility in CONSISTENT[risk]:
        declared = ActionSafety(risk=risk, reversibility=reversibility)
        assert (declared.risk, declared.reversibility) == (risk, reversibility)
    else:
        with pytest.raises(ValidationError, match="cannot be"):
            ActionSafety(risk=risk, reversibility=reversibility)


def test_undeclared_actions_are_treated_as_impactful_and_irreversible():
    assert UNDECLARED_ACTION_SAFETY.risk is RiskTier.IMPACTFUL
    assert UNDECLARED_ACTION_SAFETY.reversibility is Reversibility.IRREVERSIBLE


def test_declarations_parse_from_manifest_json():
    declared = ActionSafety.model_validate_json('{"risk": 1, "reversibility": "R0"}')
    assert declared == ActionSafety(
        risk=RiskTier.REVERSIBLE, reversibility=Reversibility.REVERSIBLE
    )
    assert declared.model_dump(mode="json") == {"risk": 1, "reversibility": "R0"}


@pytest.mark.parametrize(
    "document",
    [
        '{"risk": false, "reversibility": "R0"}',
        '{"risk": true, "reversibility": "R0"}',
        '{"risk": "1", "reversibility": "R0"}',
        '{"risk": 1.0, "reversibility": "R0"}',
        '{"risk": 5, "reversibility": "R0"}',
        '{"risk": -1, "reversibility": "R0"}',
        '{"risk": 1, "reversibility": "R4"}',
        '{"risk": 1, "reversibility": "r0"}',
        '{"risk": 1}',
        '{"reversibility": "R0"}',
        '{"risk": 1, "reversibility": "R0", "approval": "none"}',
    ],
)
def test_malformed_declarations_are_rejected(document):
    with pytest.raises(ValidationError):
        ActionSafety.model_validate_json(document)


def test_booleans_are_not_tiers_in_python_either():
    with pytest.raises(ValidationError):
        ActionSafety(risk=False, reversibility=Reversibility.REVERSIBLE)


@pytest.mark.parametrize("reversibility", [b"R0", 0, None])
def test_reversibility_must_be_text(reversibility):
    with pytest.raises(ValidationError):
        ActionSafety(risk=RiskTier.REVERSIBLE, reversibility=reversibility)


def test_plain_values_are_accepted_from_python():
    declared = ActionSafety(risk=1, reversibility="R1")
    assert (declared.risk, declared.reversibility) == (
        RiskTier.REVERSIBLE,
        Reversibility.COMPENSABLE,
    )


def test_declarations_are_immutable():
    with pytest.raises(ValidationError):
        UNDECLARED_ACTION_SAFETY.risk = RiskTier.OBSERVE
