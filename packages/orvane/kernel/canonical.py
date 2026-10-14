"""Canonical JSON: one exact byte encoding for every JSON value.

Hashes and ciphertexts are computed over bytes, so the same logical value must always produce the
same bytes. Keys are sorted, separators are compact, text is UTF-8, and non-finite floats are
refused because JSON cannot represent them. Python's float `repr` is the shortest round-trip form,
so floats survive decode and re-encode unchanged.
"""

from __future__ import annotations

import json
from contextlib import suppress

from pydantic import JsonValue


def canonical_json(value: object) -> bytes:
    """Encode a JSON value canonically.

    Args:
        value: A JSON-compatible value (dicts with string keys, lists, strings, numbers,
            booleans, `None`).

    Returns:
        Compact, key-sorted UTF-8 JSON.

    Raises:
        ValueError: For non-finite floats, circular references or text that is not valid Unicode
            (lone surrogates).
        TypeError: For values JSON cannot represent.
    """
    # Each error is raised after its `suppress` block, so it does not chain the original, which
    # holds the value itself.
    text: str | None = None
    with suppress(ValueError):
        text = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    if text is None:
        raise ValueError("JSON numbers must be finite and values must not contain themselves")
    with suppress(UnicodeEncodeError):
        return text.encode("utf-8")
    raise ValueError("JSON text must be valid UTF-8")


def decode_json(data: bytes) -> JsonValue:
    """Decode bytes produced by `canonical_json`.

    Raises:
        ValueError: If the bytes are not valid UTF-8 JSON.
    """
    with suppress(UnicodeDecodeError, json.JSONDecodeError):
        decoded: JsonValue = json.loads(data.decode("utf-8"))
        return decoded
    raise ValueError("stored bytes are not valid JSON")
