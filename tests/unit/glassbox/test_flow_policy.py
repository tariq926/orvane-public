"""The flow policy: which untrusted values may reach which sinks (U7, blueprint 34.6)."""

from __future__ import annotations

import pytest

from orvane.glassbox.errors import FlowPolicyError
from orvane.glassbox.flow_policy import Flow, parse_flow_policy, shipped_flow_policy
from orvane.kernel.risk import RiskTier
from orvane.kernel.taint import Sink, Source, Taint

POLICY = shipped_flow_policy()
WEB = frozenset({Source.WEB})


def test_the_shipped_policy_names_every_source_and_sink() -> None:
    assert set(POLICY.taints) == set(Source)
    assert set(POLICY.sinks) == set(Sink)


def test_what_the_user_says_is_trusted_and_the_web_is_not() -> None:
    assert POLICY.taint(frozenset({Source.USER_UTTERANCE})) is Taint.TRUSTED
    assert POLICY.taint(WEB) is Taint.UNTRUSTED
    assert POLICY.taint(frozenset({Source.MCP_CLIENT_REQUEST})) is Taint.UNTRUSTED_INSTRUCTION
    assert POLICY.taint(frozenset({Source.USER_UTTERANCE, Source.WEB})) is Taint.UNTRUSTED


@pytest.mark.parametrize(
    ("sink", "flow"),
    [
        (Sink.DISPLAY, Flow.ALLOW),
        (Sink.SPEECH, Flow.ALLOW),
        (Sink.TEXT, Flow.ALLOW),
        (Sink.SETTING, Flow.ALLOW),
        (Sink.APP, Flow.CONFIRM),
        (Sink.KEYSTROKES, Flow.CONFIRM),
        (Sink.URL, Flow.CONFIRM),
        (Sink.RECIPIENT, Flow.CONFIRM),
        (Sink.PATH, Flow.DENY),
        (Sink.SHELL, Flow.DENY),
        (Sink.PAYMENT, Flow.DENY),
    ],
)
def test_untrusted_values_meet_the_blueprint_rules(sink: Sink, flow: Flow) -> None:
    assert POLICY.decide(sink, WEB, risk=RiskTier.REVERSIBLE) is flow


def test_trusted_values_flow_anywhere() -> None:
    trusted = frozenset({Source.USER_UTTERANCE})

    assert {POLICY.decide(sink, trusted, risk=RiskTier.DESTRUCTIVE) for sink in Sink} == {
        Flow.ALLOW
    }


def test_an_allowed_untrusted_flow_into_tier_2_or_3_needs_confirmation() -> None:
    assert POLICY.decide(Sink.TEXT, WEB, risk=RiskTier.REVERSIBLE) is Flow.ALLOW
    assert POLICY.decide(Sink.TEXT, WEB, risk=RiskTier.IMPACTFUL) is Flow.CONFIRM
    assert POLICY.decide(Sink.TEXT, WEB, risk=RiskTier.DESTRUCTIVE) is Flow.CONFIRM


def _taint(source: Source) -> str:
    if source in {Source.USER_UTTERANCE, Source.CHANNEL_OWNER_TYPED}:
        return "trusted"
    return "untrusted_instruction" if source is Source.MCP_CLIENT_REQUEST else "untrusted"


def _document(**sinks: str) -> str:
    """A valid policy that denies everything untrusted, with `sinks` overriding rules."""
    sources = "\n".join(f"  {source.value}: {_taint(source)}" for source in Source)
    rules = {sink.value: "deny" for sink in Sink} | sinks
    sink_lines = "\n".join(f"  {name}: {rule}" for name, rule in rules.items())
    return f"version: 1\nsources:\n{sources}\nsinks:\n{sink_lines}\n"


@pytest.mark.parametrize("sink", ["path", "shell", "payment"])
def test_paths_commands_and_payments_can_never_be_loosened(sink: str) -> None:
    with pytest.raises(FlowPolicyError, match=sink):
        parse_flow_policy(_document(**{sink: "allow"}))
    with pytest.raises(FlowPolicyError, match=sink):
        parse_flow_policy(_document(**{sink: "confirm"}))


def test_a_policy_that_leaves_out_a_sink_or_source_is_refused() -> None:
    incomplete = _document().replace("  url: deny\n", "")

    with pytest.raises(FlowPolicyError):
        parse_flow_policy(incomplete)
    with pytest.raises(FlowPolicyError):
        parse_flow_policy(_document().replace("  web: untrusted\n", ""))


def test_a_policy_cannot_trust_an_mcp_request() -> None:
    for loosened in ("trusted", "untrusted"):
        document = _document().replace(
            "mcp_client_request: untrusted_instruction", f"mcp_client_request: {loosened}"
        )
        with pytest.raises(FlowPolicyError, match="mcp_client_request"):
            parse_flow_policy(document)


def test_a_policy_cannot_trust_the_web() -> None:
    with pytest.raises(FlowPolicyError, match="web"):
        parse_flow_policy(_document().replace("  web: untrusted\n", "  web: trusted\n"))


def test_the_baseline_test_document_is_itself_valid() -> None:
    assert parse_flow_policy(_document()).sinks[Sink.TEXT].value == "deny"
