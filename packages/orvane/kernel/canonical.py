"""Canonical JSON: one exact byte encoding for every JSON value.

Hashes and ciphertexts are computed over bytes, so the same logical value must always produce the
same bytes. Keys are sorted, separators are compact, text is UTF-8, and non-finite floats are
refused because JSON cannot represent them. Python's float `repr` is the shortest round-trip form,
so floats survive decode and re-encode unchanged.
"""

from __future__ import annotations

import json

from pydantic import JsonValue


def canonical_json(value: object) -> bytes:
    """Encode a JSON value canonically.

    Args:
        value: A JSON-compatible value (dicts with string keys, lists, strings, numbers,
            booleans, `None`).

    Returns:
        Compact, key-sorted UTF-8 JSON.

    Raises:
        ValueError: For non-finite floats or text that is not valid Unicode (lone surrogates).
        TypeError: For values JSON cannot represent.
    """
    try:
        text = json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    except ValueError as err:
        raise ValueError("JSON numbers must be finite") from err
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError as err:
        raise ValueError("JSON text must be valid UTF-8") from err


def decode_json(data: bytes) -> JsonValue:
    """Decode bytes produced by `canonical_json`.

    Raises:
        ValueError: If the bytes are not valid UTF-8 JSON.
    """
    try:
        decoded: JsonValue = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise ValueError("stored bytes are not valid JSON") from err
    return decoded
