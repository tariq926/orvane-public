"""Classify text about to leave this computer: Secret, Personal, or Public (U14).

The egress gate runs this over the decoded URL and body of every internet request, and refuses
anything above what the route may carry. It recognises shapes, not meaning: the Secrets Shield's
secret shapes are Secret; email addresses and international phone numbers are Personal; the rest
is Public. Personal facts with no such shape are the caller's to declare.
"""

from __future__ import annotations

import re
from typing import Final

from orvane.common.secrets_shield import find_secrets
from orvane.kernel.data_classes import DataClass

_EMAIL: Final = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}")
_INTERNATIONAL_PHONE: Final = re.compile(r"(?<![\w+])\+\d(?:[ \-]?\d){7,14}(?!\d)")
"""E.164 numbers, optionally spaced: `+254712345678`, `+44 20 7946 0958`."""

_ORDER: Final = (DataClass.PUBLIC, DataClass.PERSONAL, DataClass.SENSITIVE, DataClass.SECRET)


def classify_outgoing(text: str) -> DataClass:
    """Return the most sensitive class `text` is recognised to carry."""
    if find_secrets(text):
        return DataClass.SECRET
    if _EMAIL.search(text) or _INTERNATIONAL_PHONE.search(text):
        return DataClass.PERSONAL
    return DataClass.PUBLIC


def rank(data_class: DataClass) -> int:
    """Order data classes from least (Public, 0) to most protected (Secret, 3)."""
    return _ORDER.index(data_class)


def most_sensitive(*classes: DataClass) -> DataClass:
    """Return the most protected of `classes` (Public when there are none)."""
    return max(classes, key=rank, default=DataClass.PUBLIC)
