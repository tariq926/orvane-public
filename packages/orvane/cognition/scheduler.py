"""Model scheduler: warm keep-alive and battery-aware tier swap (blueprint U3, feature 72).

Wraps tier settings so callers still ask by tier name. On battery (or when capacity is low),
the scheduler shortens keep-alive and can redirect a tier to a smaller configured model.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final, Protocol, final

from orvane.cognition.tiers import KeepAlive, ModelName, ModelsConfig, Tier, TierSettings
from orvane.common.log import get_logger

_log = get_logger(__name__)

DEFAULT_BATTERY_KEEP_ALIVE: Final = "5m"
LOW_CAPACITY_PERCENT: Final = 20


class PowerSource(StrEnum):
    """Where the machine is drawing power from."""

    AC = "ac"
    BATTERY = "battery"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class PowerState:
    """Snapshot of power conditions that affect model choice."""

    source: PowerSource
    capacity_percent: int | None
    """0 to 100 when known; None when the OS does not report it."""


class PowerProbe(Protocol):
    """Reads battery and AC state without blocking the event loop when called via to_thread."""

    def read(self) -> PowerState:
        """Return the current power state."""
        ...


@final
class SysfsPowerProbe:
    """Linux sysfs reader under `/sys/class/power_supply`."""

    def __init__(self, root: Path | None = None) -> None:
        """Use `root` as the power_supply directory (tests inject a fake tree)."""
        self._root = root if root is not None else Path("/sys/class/power_supply")

    def read(self) -> PowerState:
        """Inspect BAT* and AC* nodes; unknown when none are present."""
        batteries = sorted(self._root.glob("BAT*"))
        if not batteries:
            return PowerState(PowerSource.UNKNOWN, None)
        battery = batteries[0]
        status = _read_text(battery / "status").lower()
        capacity = _read_int(battery / "capacity")
        if status in {"charging", "full"}:
            return PowerState(PowerSource.AC, capacity)
        if status in {"discharging", "not charging"}:
            return PowerState(PowerSource.BATTERY, capacity)
        mains = list(self._root.glob("AC*")) + list(self._root.glob("ADP*"))
        for adapter in mains:
            if _read_text(adapter / "online") == "1":
                return PowerState(PowerSource.AC, capacity)
        return PowerState(PowerSource.BATTERY if status else PowerSource.UNKNOWN, capacity)


@dataclass(frozen=True, slots=True)
class BatteryPolicy:
    """How tiers change on battery.

    Attributes:
        keep_alive: Keep-alive while on battery or below the capacity floor.
        capacity_floor: Capacity at or below which battery policy applies even on AC (thermal
            stand-in until a real thermal probe exists).
        model_overrides: Optional smaller model per tier while the policy is active.
    """

    keep_alive: KeepAlive = DEFAULT_BATTERY_KEEP_ALIVE
    capacity_floor: int = LOW_CAPACITY_PERCENT
    model_overrides: dict[Tier, ModelName] | None = None


@final
class ModelScheduler:
    """Resolves effective tier settings from config plus live power state."""

    def __init__(
        self,
        config: ModelsConfig,
        probe: PowerProbe,
        *,
        policy: BatteryPolicy | None = None,
    ) -> None:
        """Bind `config` and `probe`; `policy` defaults to a short keep-alive on battery."""
        self._config = config
        self._probe = probe
        self._policy = policy or BatteryPolicy()

    def settings(self, tier: Tier) -> TierSettings:
        """Return the settings `tier` should use right now."""
        base = self._config.settings(tier)
        power = self._probe.read()
        if not self._battery_mode(power):
            return base
        model = base.model
        overrides = self._policy.model_overrides or {}
        if tier in overrides:
            model = overrides[tier]
            _log.info("cognition.battery_model_swap", tier=tier.value)
        return TierSettings(
            model=model,
            temperature=base.temperature,
            num_ctx=base.num_ctx,
        )

    def keep_alive(self) -> KeepAlive:
        """Effective backend keep-alive for the next call."""
        power = self._probe.read()
        if self._battery_mode(power):
            return self._policy.keep_alive
        return self._config.backend.keep_alive

    def _battery_mode(self, power: PowerState) -> bool:
        if power.source is PowerSource.BATTERY:
            return True
        return (
            power.capacity_percent is not None
            and power.capacity_percent <= self._policy.capacity_floor
        )


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii").strip()
    except OSError:
        return ""


def _read_int(path: Path) -> int | None:
    raw = _read_text(path)
    if raw.isdigit():
        return int(raw)
    return None
