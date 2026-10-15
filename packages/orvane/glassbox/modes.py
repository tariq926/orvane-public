"""Operating modes bundle which risk tiers may run (U13 skeleton)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final, Self

from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator, model_validator

from orvane.common.documents import read_document
from orvane.kernel.risk import RiskTier

DEFAULT_MODES_PATH: Final = Path("config/modes.yaml")


class ModeDefinition(BaseModel):
    """One named mode."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    allow_tiers: tuple[RiskTier, ...] = Field(min_length=1)
    confirm_tiers: tuple[RiskTier, ...] = ()

    @field_validator("allow_tiers", "confirm_tiers", mode="before")
    @classmethod
    def _coerce_tiers(cls, value: object) -> tuple[RiskTier, ...]:
        if isinstance(value, tuple):
            items = value
        elif isinstance(value, list):
            items = tuple(value)
        else:
            raise TypeError("tiers must be a list")
        return tuple(RiskTier(int(item)) for item in items)

    @model_validator(mode="after")
    def _confirm_subset(self) -> Self:
        if any(tier not in self.allow_tiers for tier in self.confirm_tiers):
            raise ValueError("confirm_tiers must be a subset of allow_tiers")
        return self


class ModesDocument(RootModel[dict[str, ModeDefinition]]):
    """Top-level mapping of mode name to definition."""

    model_config = ConfigDict(frozen=True)


@dataclass(frozen=True, slots=True)
class ModesConfig:
    """Loaded modes with a default name."""

    modes: dict[str, ModeDefinition]
    default_mode: str = "default"

    @classmethod
    def load(cls, path: Path = DEFAULT_MODES_PATH) -> Self:
        """Load modes from `path`.

        Raises:
            DocumentError: If the file is invalid.
            ValueError: If `default` is missing.
        """
        document = read_document(path)
        parsed = ModesDocument.model_validate(document)
        if "default" not in parsed.root:
            raise ValueError("modes must define a default mode")
        return cls(modes=dict(parsed.root))

    def get(self, name: str) -> ModeDefinition:
        """Return mode `name`, falling back to default if unknown."""
        return self.modes.get(name, self.modes[self.default_mode])
