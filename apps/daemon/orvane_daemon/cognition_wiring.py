"""Construct the optional Ollama-backed model client."""

from __future__ import annotations

from pathlib import Path

from orvane.cognition.client import ModelClient
from orvane.cognition.ollama import OllamaBackend, OllamaHttpClient
from orvane.cognition.runtime_owner import runtime_owner_guard
from orvane.cognition.scheduler import ModelScheduler, SysfsPowerProbe
from orvane.cognition.tiers import DisabledTier, Tier, load_models_config
from orvane.common.clock import SystemMonotonicClock
from orvane.kernel.bus import EventBus
from orvane.kernel.writer import EventWriter


def build_model_client(
    config_dir: Path, bus: EventBus
) -> tuple[ModelClient | None, OllamaHttpClient | None]:
    """Load models config and wire writers to the event bus."""
    models_path = config_dir / "models.yaml"
    if not models_path.is_file():
        return None, None
    try:
        config = load_models_config(models_path)
    except OSError:
        return None, None
    writers = {
        tier: EventWriter(bus, actor=tier.actor)
        for tier in Tier
        if not isinstance(config.tiers[tier], DisabledTier)
    }
    guard = runtime_owner_guard(config.backend)
    http = OllamaHttpClient(config.backend, guard=guard)
    backend = OllamaBackend(http)
    scheduler = ModelScheduler(config, SysfsPowerProbe())
    client = ModelClient(
        config=config,
        backend=backend,
        clock=SystemMonotonicClock(),
        writers=writers,
        scheduler=scheduler,
    )
    return client, http
