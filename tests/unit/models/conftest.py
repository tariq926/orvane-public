"""Fixtures for model supply-chain tests."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A private models root, as `ModelStore.prepare` would create it."""
    path = tmp_path / "models"
    path.mkdir(mode=0o700)
    return path
