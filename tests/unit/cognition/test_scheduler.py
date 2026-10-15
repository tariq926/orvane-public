"""Battery-aware model scheduler."""

from __future__ import annotations

import json
from pathlib import Path

from orvane.cognition.scheduler import (
    BatteryPolicy,
    ModelScheduler,
    PowerSource,
    PowerState,
    SysfsPowerProbe,
)
from orvane.cognition.tiers import ModelsConfig, Tier

_CONFIG = ModelsConfig.model_validate_json(
    json.dumps(
        {
            "backend": {
                "kind": "ollama",
                "base_url": "http://127.0.0.1:11434",
                "keep_alive": "30m",
                "trusted_users": [],
            },
            "default_model": "big:7b",
            "tiers": {
                "router": {"model": "big:7b", "temperature": 0.0, "num_ctx": 4096},
                "reasoner": {"model": "big:7b", "temperature": 0.3, "num_ctx": 8192},
                "deep": {"model": "big:7b", "temperature": 0.4, "num_ctx": 8192},
                "quarantine": {"model": "big:7b", "temperature": 0.0, "num_ctx": 4096},
                "vision": {"model": None},
            },
        }
    )
)


class _Probe:
    def __init__(self, state: PowerState) -> None:
        self._state = state

    def read(self) -> PowerState:
        return self._state


def test_ac_keeps_configured_keep_alive() -> None:
    scheduler = ModelScheduler(_CONFIG, _Probe(PowerState(PowerSource.AC, 90)))
    assert scheduler.keep_alive() == "30m"


def test_battery_shortens_keep_alive_and_can_swap_model() -> None:
    policy = BatteryPolicy(model_overrides={Tier.ROUTER: "small:1b"})
    scheduler = ModelScheduler(_CONFIG, _Probe(PowerState(PowerSource.BATTERY, 40)), policy=policy)
    assert scheduler.keep_alive() == "5m"
    assert scheduler.settings(Tier.ROUTER).model == "small:1b"


def test_sysfs_probe_reads_fake_tree(tmp_path: Path) -> None:
    bat = tmp_path / "BAT0"
    bat.mkdir()
    (bat / "status").write_text("Discharging\n", encoding="ascii")
    (bat / "capacity").write_text("55\n", encoding="ascii")
    state = SysfsPowerProbe(tmp_path).read()
    assert state.source is PowerSource.BATTERY
    assert state.capacity_percent == 55
