"""The Secrets Shield: finds passwords, keys and card numbers and keeps them out of sight (60).

Orvane speaks, shows and records text that can contain secrets: a password said aloud, a key
pasted into a note, a token a model echoes back. The shield replaces each secret with a mark
before text is spoken, shown or recorded, so a secret is never read aloud or kept in the Ledger.

It favours precision: every detector matches a known shape (a PEM block, a provider's token
prefix, a Luhn-valid card number, a value after "password is") and nothing is guessed from
entropy, so file names, ids and prose pass through untouched. A secret in an unknown shape can
slip by; the shield is a safety net under the rule that secrets are not handled as text at all.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

SECRET_MARK: Final = "[secret]"  # noqa: S105  # nosec B105 - the mark that replaces a secret
SPOKEN_SECRET: Final = "a secret"  # noqa: S105  # nosec B105 - what is said in its place


class SecretKind(StrEnum):
    """What kind of secret was found."""

    PRIVATE_KEY = "private_key"
    CLOUD_KEY = "cloud_key"
    API_TOKEN = "api_token"  # noqa: S105  # nosec B105 - a kind of secret, not one
    PASSWORD = "password"  # noqa: S105  # nosec B105 - a kind of secret, not one
    CARD = "card"


@dataclass(frozen=True, slots=True)
class Finding:
    """One secret: its kind and where it lies in the text (`text[start:end]`)."""

    kind: SecretKind
    start: int
    end: int


_WHOLE: Final = (
    (
        SecretKind.PRIVATE_KEY,
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL
        ),
    ),
    (SecretKind.CLOUD_KEY, re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (SecretKind.CLOUD_KEY, re.compile(r"\bAIza[0-9A-Za-z_\-]{35}(?![0-9A-Za-z_\-])")),
    (SecretKind.API_TOKEN, re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    (SecretKind.API_TOKEN, re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    (SecretKind.API_TOKEN, re.compile(r"\bsk-(?:proj-|ant-api\d\d-)?[A-Za-z0-9_\-]{20,}")),
    (SecretKind.API_TOKEN, re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}")),
    (
        SecretKind.API_TOKEN,
        re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.eyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}"),
    ),
)
"""Secrets recognised by their own shape; the whole match is the secret."""

_VALUE: Final = (
    (SecretKind.API_TOKEN, re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/\-]{16,}=*)")),
    (
        SecretKind.PASSWORD,
        re.compile(
            r"(?i)\b(?:password|passwd|passphrase|passcode|pwd|pin|secret|token"
            r"|api[_\-]?key|access[_\-]?key|private[_\-]?key|client[_\-]?secret)"
            r"\s*(?:\bis\b|:|=)\s*(\S+)"
        ),
    ),
    (SecretKind.PASSWORD, re.compile(r"(?i)\b(?:pin|passcode)\s+(\d{4,8})\b")),
)
"""Secrets named by what precedes them; only the captured value is the secret."""

_CARD: Final = re.compile(r"(?<![\d])(?:\d[ \-]?){12,18}\d(?![\d])")


def find_secrets(text: str) -> tuple[Finding, ...]:
    """Return every secret in `text`, in order; overlapping matches are merged into one."""
    found: list[Finding] = []
    for kind, pattern in _WHOLE:
        found.extend(Finding(kind, m.start(), m.end()) for m in pattern.finditer(text))
    for kind, pattern in _VALUE:
        found.extend(Finding(kind, m.start(1), m.end(1)) for m in pattern.finditer(text))
    found.extend(
        Finding(SecretKind.CARD, m.start(), m.end())
        for m in _CARD.finditer(text)
        if _luhn(re.sub(r"\D", "", m.group()))
    )
    return _merged(found)


def shield(text: str, *, replacement: str = SECRET_MARK) -> str:
    """Return `text` with every secret replaced by `replacement`."""
    parts: list[str] = []
    cursor = 0
    for finding in find_secrets(text):
        parts.append(text[cursor : finding.start])
        parts.append(replacement)
        cursor = finding.end
    parts.append(text[cursor:])
    return "".join(parts)


def _merged(found: list[Finding]) -> tuple[Finding, ...]:
    """Merge overlaps, keeping the kind of the first-starting (then longest) finding."""
    merged: list[Finding] = []
    for finding in sorted(found, key=lambda f: (f.start, -f.end)):
        if merged and finding.start < merged[-1].end:
            last = merged[-1]
            merged[-1] = Finding(last.kind, last.start, max(last.end, finding.end))
            continue
        merged.append(finding)
    return tuple(merged)


def _luhn(digits: str) -> bool:
    """Whether `digits` passes the Luhn check every payment card number satisfies."""
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value = value * 2 - 9 if value > 4 else value * 2  # noqa: PLR2004 - the Luhn rule
        total += value
    return total % 10 == 0
