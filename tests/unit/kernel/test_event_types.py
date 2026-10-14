"""The kernel's own event schemas, and golden records that every schema change must keep valid."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from orvane.kernel.data_classes import DataClass
from orvane.kernel.event_types import RedactionMeta, RedactionScope
from orvane.kernel.events import KeyId, NewEvent
from orvane.kernel.registry import EventRegistry

GOLDEN = Path(__file__).parents[2] / "golden" / "events"
KERNEL_REGISTRY = EventRegistry()

KEY_A = KeyId("key_0123456789abcdef0123456789abcdef")
KEY_B = KeyId("key_fedcba9876543210fedcba9876543210")


def golden_cases() -> list[tuple[str, dict[str, object]]]:
    return [
        (path.name.removesuffix(".json"), case)
        for path in sorted(GOLDEN.glob("*.json"))
        for case in json.loads(path.read_text(encoding="utf-8"))
    ]


def test_every_kernel_event_type_has_golden_records():
    recorded = {path.name.removesuffix(".json") for path in GOLDEN.glob("*.json")}
    assert recorded == KERNEL_REGISTRY.types


@pytest.mark.parametrize(("event_type", "case"), golden_cases())
def test_golden_records_still_validate(event_type, case):
    KERNEL_REGISTRY.validate(NewEvent.model_validate_json(json.dumps({**case, "type": event_type})))


def redaction_meta(**overrides) -> RedactionMeta:
    fields = {
        "scope": RedactionScope.SUBJECT,
        "categories": (DataClass.PERSONAL, DataClass.SENSITIVE),
        "keys_shredded": 2,
        "key_ids": (KEY_A, KEY_B),
    }
    fields.update(overrides)
    return RedactionMeta(**fields)


def test_redaction_metadata_round_trips_through_json():
    meta = redaction_meta()
    assert RedactionMeta.model_validate_json(meta.model_dump_json(), strict=True) == meta


@pytest.mark.parametrize(
    "overrides",
    [
        {"keys_shredded": 3},
        {"keys_shredded": 0, "key_ids": ()},
        {"categories": ()},
        {"categories": (DataClass.SENSITIVE, DataClass.PERSONAL)},
        {"categories": (DataClass.PERSONAL, DataClass.PERSONAL)},
        {"categories": (DataClass.PERSONAL, DataClass.SECRET)},
        {"key_ids": (KEY_A, KEY_A)},
        {"key_ids": (KEY_A, "key_123")},
    ],
)
def test_inconsistent_redaction_metadata_is_rejected(overrides):
    with pytest.raises(ValidationError):
        redaction_meta(**overrides)
