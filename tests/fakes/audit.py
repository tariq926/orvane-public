"""A sound installation's audit facts, for tests that change one thing and watch the audit."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from orvane.glassbox.modes import ModeDefinition
from orvane.glassbox.self_audit import AuditFacts, Listener, ModelFact, PathFact, PathRole
from orvane.kernel.risk import RiskTier

UID = 1000

SOUND = AuditFacts(
    uid=UID,
    listeners=(Listener("127.0.0.1", 8765), Listener("::1", 8765)),
    paths=(
        PathFact(PathRole.PRIVATE, Path("/d"), 0o700, UID),
        PathFact(PathRole.PRIVATE, Path("/d/ledger.db"), 0o600, UID),
        PathFact(PathRole.CONFIG, Path("/c/modes.yaml"), 0o644, UID),
    ),
    keys={"ledger-master-key": True, "daemon-client-token": True},
    modes={
        "default": ModeDefinition(allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE)),
        "dev": ModeDefinition(
            allow_tiers=(RiskTier.OBSERVE, RiskTier.REVERSIBLE, RiskTier.DESTRUCTIVE),
            confirm_tiers=(RiskTier.DESTRUCTIVE,),
        ),
    },
    safe_mode=False,
    outbox_orphans=0,
    models=(ModelFact("whisper-small-en-int8", "MIT", intact=True),),
    exposed_services=(),
    runtime_models=(),
)


def sound_facts(**changes: object) -> AuditFacts:
    """The sound installation, with `changes` applied."""
    return replace(SOUND, **changes)  # type: ignore[arg-type]  # dataclasses.replace takes typed fields
