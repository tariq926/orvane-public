"""The security self-audit: each check passes on a sound setup and flags the unsafe one."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from fakes.audit import SOUND, UID

from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.self_audit import (
    AuditFacts,
    Listener,
    ModelFact,
    PathFact,
    PathRole,
    RuntimeModelFact,
    Status,
    audit,
)
from orvane.kernel.risk import RiskTier


def _status(facts: AuditFacts, check: str) -> Status:
    return next(f.status for f in audit(facts).findings if f.check == check)


def test_a_sound_setup_passes_every_check() -> None:
    report = audit(SOUND)

    assert report.status is Status.OK
    assert {f.status for f in report.findings} == {Status.OK}
    assert {f.check for f in report.findings} == {
        "not_root",
        "loopback_only",
        "private_data",
        "config_protected",
        "keys",
        "policy",
        "models",
        "safe_mode",
        "outbox_orphans",
        "local_services_exposed",
        "runtime_models",
    }


def test_running_as_root_fails() -> None:
    assert _status(replace(SOUND, uid=0), "not_root") is Status.FAIL


@pytest.mark.parametrize(
    "address",
    ["0.0.0.0", "::", "192.168.1.20", "::ffff:10.0.0.2"],  # noqa: S104 - exposures the audit must catch
)
def test_listening_beyond_loopback_fails(address: str) -> None:
    facts = replace(SOUND, listeners=(*SOUND.listeners, Listener(address, 8765)))

    report = audit(facts)

    assert _status(facts, "loopback_only") is Status.FAIL
    assert report.status is Status.FAIL


@pytest.mark.parametrize("address", ["127.0.0.1", "127.8.9.10", "::1", "::ffff:127.0.0.1"])
def test_every_form_of_loopback_passes(address: str) -> None:
    assert _status(replace(SOUND, listeners=(Listener(address, 1),)), "loopback_only") is Status.OK


@pytest.mark.parametrize(("mode", "owner"), [(0o755, UID), (0o640, UID), (0o600, 0)])
def test_private_data_readable_by_others_or_owned_by_another_fails(mode: int, owner: int) -> None:
    exposed = PathFact(PathRole.PRIVATE, Path("/d/ledger.db"), mode, owner)
    facts = replace(SOUND, paths=(*SOUND.paths, exposed))

    finding = next(f for f in audit(facts).findings if f.check == "private_data")

    assert finding.status is Status.FAIL
    assert "/d/ledger.db" in finding.detail
    assert finding.fix is not None and "chmod" in finding.fix


@pytest.mark.parametrize("mode", [0o666, 0o664, 0o775])
def test_config_writable_by_others_fails(mode: int) -> None:
    loose = PathFact(PathRole.CONFIG, Path("/c/modes.yaml"), mode, UID)

    assert _status(replace(SOUND, paths=(loose,)), "config_protected") is Status.FAIL


def test_a_missing_key_is_a_warning() -> None:
    facts = replace(SOUND, keys={"ledger-master-key": True, "daemon-client-token": False})

    assert _status(facts, "keys") is Status.WARN


def test_a_mode_allowing_tier_3_unconfirmed_fails() -> None:
    loose = ModeDefinition(allow_tiers=(RiskTier.OBSERVE, RiskTier.DESTRUCTIVE))

    assert _status(replace(SOUND, modes={"default": loose}), "policy") is Status.FAIL


def test_a_mode_listing_tier_4_is_a_warning() -> None:
    odd = ModeDefinition(
        allow_tiers=(RiskTier.OBSERVE, RiskTier.FORBIDDEN), confirm_tiers=(RiskTier.FORBIDDEN,)
    )

    assert _status(replace(SOUND, modes={"odd": odd}), "policy") is Status.WARN


def test_a_tampered_model_fails_and_an_unknown_licence_warns() -> None:
    tampered = replace(SOUND, models=(ModelFact("whisper", "MIT", intact=False),))
    restricted = replace(SOUND, models=(ModelFact("llama", "Llama-3-Community", intact=True),))

    assert _status(tampered, "models") is Status.FAIL
    assert _status(restricted, "models") is Status.WARN


def test_safe_mode_and_orphans_are_warnings() -> None:
    assert _status(replace(SOUND, safe_mode=True), "safe_mode") is Status.WARN
    assert _status(replace(SOUND, outbox_orphans=2), "outbox_orphans") is Status.WARN


def test_checks_without_facts_are_skipped_not_passed() -> None:
    facts = replace(SOUND, listeners=None, safe_mode=None, outbox_orphans=None, models=None)

    report = audit(facts)

    skipped = {f.check for f in report.findings if f.status is Status.SKIP}
    assert skipped == {"loopback_only", "safe_mode", "outbox_orphans", "models"}
    assert report.status is Status.OK


def test_the_worst_finding_decides_the_status() -> None:
    warned = replace(SOUND, safe_mode=True)
    failed = replace(warned, uid=0)

    assert audit(warned).status is Status.WARN
    assert audit(failed).status is Status.FAIL
    assert "not_root" in [f.check for f in audit(failed).failures]


def test_group_access_is_fine_when_the_group_is_the_users_own() -> None:
    own_group = (
        PathFact(PathRole.CONFIG, Path("/c"), 0o775, UID, group_private=True),
        PathFact(PathRole.CONFIG, Path("/c/modes.yaml"), 0o664, UID, group_private=True),
        PathFact(PathRole.PRIVATE, Path("/d"), 0o770, UID, group_private=True),
    )

    report = audit(replace(SOUND, paths=own_group))

    assert {f.check: f.status for f in report.findings}["config_protected"] is Status.OK
    assert {f.check: f.status for f in report.findings}["private_data"] is Status.OK


@pytest.mark.parametrize(("role", "mode"), [(PathRole.CONFIG, 0o666), (PathRole.PRIVATE, 0o604)])
def test_world_access_fails_even_with_a_private_group(role: PathRole, mode: int) -> None:
    world = PathFact(role, Path("/x"), mode, UID, group_private=True)

    assert audit(replace(SOUND, paths=(world,))).status is Status.FAIL


def test_a_service_reachable_from_other_computers_is_a_warning() -> None:
    exposed = replace(SOUND, exposed_services=("Ollama (port 11434)",))

    assert _status(exposed, "local_services_exposed") is Status.WARN
    finding = next(f for f in audit(exposed).findings if f.check == "local_services_exposed")
    assert "Ollama (port 11434)" in finding.detail
    assert finding.fix is not None and "127.0.0.1" in finding.fix


def test_local_services_on_this_computer_only_pass() -> None:
    assert _status(replace(SOUND, exposed_services=()), "local_services_exposed") is Status.OK


def test_unknown_service_exposure_is_skipped() -> None:
    assert _status(replace(SOUND, exposed_services=None), "local_services_exposed") is Status.SKIP


def _runtime(
    *, installed: bool = True, pinned: bool = True, intact: bool = True, licence: str = "Apache-2.0"
) -> AuditFacts:
    fact = RuntimeModelFact("planner:4b", installed, pinned, intact, licence)
    return replace(SOUND, runtime_models=(fact,))


def test_a_runtime_model_whose_weights_changed_fails() -> None:
    facts = _runtime(intact=False)

    assert _status(facts, "runtime_models") is Status.FAIL
    finding = next(f for f in audit(facts).findings if f.check == "runtime_models")
    assert "planner:4b" in finding.detail
    assert finding.fix is not None and "orvane models pin" in finding.fix


def test_an_unpinned_runtime_model_warns() -> None:
    assert _status(_runtime(pinned=False), "runtime_models") is Status.WARN


def test_a_configured_model_that_is_not_installed_warns() -> None:
    assert _status(_runtime(installed=False), "runtime_models") is Status.WARN


def test_a_runtime_model_under_an_unknown_licence_warns() -> None:
    assert _status(_runtime(licence="unknown"), "runtime_models") is Status.WARN


def test_pinned_intact_openly_licensed_runtime_models_pass() -> None:
    assert _status(_runtime(), "runtime_models") is Status.OK


def test_an_unreachable_runtime_is_skipped() -> None:
    assert _status(replace(SOUND, runtime_models=None), "runtime_models") is Status.SKIP
