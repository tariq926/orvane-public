"""Schemas of the events the kernel itself writes (ADR 0004).

Schemas are frozen, forbid unknown fields and are validated in strict JSON mode, exactly as stored
records are decoded. Evolve them only compatibly (new optional fields with defaults); anything
else needs a new event type. `tests/golden/events` pins the shape of every kernel type.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Final, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from orvane.kernel.data_classes import DataClass
from orvane.kernel.events import KeyIdField

MODEL_CALL_EVENT_TYPE: Final = "model.call"


class Empty(BaseModel):
    """A payload or metadata with no fields."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class RedactionScope(StrEnum):
    """What triggered a redaction."""

    SUBJECT = "subject"
    RETENTION = "retention"


class RedactionMeta(BaseModel):
    """What a `redaction` records about the keys it shredded, and never what they protected.

    Attributes:
        scope: What triggered it.
        categories: Data classes of the shredded keys, sorted and without repeats.
        keys_shredded: How many keys were shredded; always `len(key_ids)`.
        key_ids: The opaque ids of the shredded keys, which link the redaction to the events it
            made unreadable without naming their subject.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    scope: RedactionScope
    categories: Annotated[tuple[DataClass, ...], Field(min_length=1)]
    keys_shredded: Annotated[int, Field(ge=1)]
    key_ids: Annotated[tuple[KeyIdField, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.categories != tuple(sorted(set(self.categories))):
            raise ValueError("categories must be sorted and unique")
        if DataClass.SECRET in self.categories:
            raise ValueError("secret data is never stored, so it cannot be shredded")
        if len(set(self.key_ids)) != len(self.key_ids):
            raise ValueError("key ids must be unique")
        if self.keys_shredded != len(self.key_ids):
            raise ValueError("keys_shredded must count key_ids")
        return self


class ModelCall(BaseModel):
    """One model request and the response it produced, as JSON (payload of `model.call`)."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    request: JsonValue
    response: JsonValue
