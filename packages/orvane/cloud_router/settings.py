"""`config/cloud.yaml`: whether the Cloud Router is on, and within what limits (4.7)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from orvane.cognition.tiers import ModelName
from orvane.common.documents import DocumentError, read_document

CLOUD_SETTINGS_FILENAME: Final = "cloud.yaml"


class CloudSettings(BaseModel):
    """The Cloud Router's settings; every default keeps data on this computer."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    enabled: bool = False
    provider: Literal["gemini"] = "gemini"
    model: ModelName = "gemini-3.5-flash"
    allow_personal: bool = False
    """Whether planning (which carries what the user says, Personal) may use the cloud."""
    daily_request_cap: Annotated[int, Field(ge=1, le=100_000)] = 200
    price_per_million_input_minor: Annotated[int, Field(ge=0)] = 0
    price_per_million_output_minor: Annotated[int, Field(ge=0)] = 0


def load_cloud_settings(path: Path) -> CloudSettings:
    """Load the settings; off when the file is absent.

    Raises:
        ValueError: The file exists but is not valid cloud settings (never quoting it).
    """
    if not path.exists():
        return CloudSettings()
    try:
        return CloudSettings.model_validate(read_document(path), strict=True)
    except (DocumentError, ValidationError):
        pass
    raise ValueError(f"{CLOUD_SETTINGS_FILENAME} is not valid cloud settings")
