"""Where the cloud model's key lives: the OS keychain, under Orvane's service name (4.7)."""

from __future__ import annotations

from typing import Final

CLOUD_KEY_ENTRY: Final = "gemini-api-key"
"""The keychain entry for the Gemini key; its value is Secret and never leaves the keychain
except as the `x-goog-api-key` header of a cloud call."""
