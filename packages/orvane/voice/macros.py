"""Voice macros: named multi-step workflows triggered by speech (blueprint feature 22).

A macro matches when the transcript contains its trigger phrase (case-insensitive). Expansion
yields the configured step phrases, each handled like a separate typed utterance by the caller.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from orvane.common.documents import DocumentError, read_document
from orvane.common.errors import OrvaneError

MAX_MACROS: Final = 64
MAX_STEPS: Final = 16
Trigger = Annotated[str, StringConstraints(min_length=2, max_length=120)]
StepPhrase = Annotated[str, StringConstraints(min_length=1, max_length=400)]


class MacroConfigError(OrvaneError):
    """The voice-macros document is missing, malformed or inconsistent."""


class VoiceMacroModel(BaseModel):
    """One named macro in `config/voice-macros.yaml`."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    id: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
    trigger: Trigger
    steps: list[StepPhrase] = Field(min_length=1, max_length=MAX_STEPS)


class VoiceMacrosDocument(BaseModel):
    """The contents of `config/voice-macros.yaml`."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    version: int = Field(ge=1, le=1)
    macros: list[VoiceMacroModel] = Field(max_length=MAX_MACROS)


@dataclass(frozen=True, slots=True)
class VoiceMacro:
    """A matched macro ready to expand."""

    id: str
    trigger: str
    steps: tuple[str, ...]


def load_voice_macros(path: Path) -> tuple[VoiceMacro, ...]:
    """Load macros from `path`.

    Raises:
        MacroConfigError: The file is missing or invalid.
    """
    try:
        raw = read_document(path)
    except DocumentError as err:
        raise MacroConfigError("voice macros could not be read") from err
    try:
        document = VoiceMacrosDocument.model_validate(raw)
    except ValidationError as err:
        raise MacroConfigError("voice macros are malformed") from err
    return tuple(
        VoiceMacro(id=item.id, trigger=item.trigger, steps=tuple(item.steps))
        for item in document.macros
    )


def match_macro(transcript: str, macros: tuple[VoiceMacro, ...]) -> VoiceMacro | None:
    """Return the first macro whose trigger appears in `transcript`, or None."""
    haystack = " ".join(transcript.lower().split())
    if not haystack:
        return None
    for macro in macros:
        needle = " ".join(macro.trigger.lower().split())
        if needle and re.search(rf"(?:^|\b){re.escape(needle)}(?:\b|$)", haystack):
            return macro
    return None
