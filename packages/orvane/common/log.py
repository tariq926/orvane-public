"""Structured logging that redacts secrets before anything is written.

Log events, not prose: `log.info("action.verified", tool="files.move", rung=1)`.
Each event becomes one JSON object. Fields whose names look like credentials are
replaced with a marker at any depth, so a careless call cannot leak a secret.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping

REDACTED = "[redacted]"

_SECRET_FIELD = re.compile(
    r"pass(word|phrase)?|secret|token|api[_-]?key|private[_-]?key|credential|authorization|cookie",
    re.IGNORECASE,
)


def redact(fields: Mapping[str, object]) -> dict[str, object]:
    """Return a copy of `fields` with credential-like values replaced.

    Args:
        fields: Structured log fields, possibly nested.

    Returns:
        A new dictionary that is safe to serialize into a log line.
    """
    clean: dict[str, object] = {}
    for name, value in fields.items():
        if _SECRET_FIELD.search(name):
            clean[name] = REDACTED
        elif isinstance(value, Mapping):
            clean[name] = redact({str(key): item for key, item in value.items()})
        else:
            clean[name] = value
    return clean


class Logger:
    """A structured logger that writes one redacted JSON object per event."""

    def __init__(self, sink: logging.Logger) -> None:
        """Wrap a standard-library logger.

        Args:
            sink: Destination for the formatted log lines.
        """
        self._sink = sink

    def debug(self, event: str, **fields: object) -> None:
        """Log a debug-level event."""
        self._emit(logging.DEBUG, event, fields)

    def info(self, event: str, **fields: object) -> None:
        """Log an info-level event."""
        self._emit(logging.INFO, event, fields)

    def warning(self, event: str, **fields: object) -> None:
        """Log a warning-level event."""
        self._emit(logging.WARNING, event, fields)

    def error(self, event: str, **fields: object) -> None:
        """Log an error-level event."""
        self._emit(logging.ERROR, event, fields)

    def _emit(self, level: int, event: str, fields: Mapping[str, object]) -> None:
        # Checking first avoids redacting and serializing events nobody will see.
        if not self._sink.isEnabledFor(level):
            return
        line = json.dumps({"event": event, **redact(fields)}, default=str, sort_keys=True)
        self._sink.log(level, line)


def get_logger(name: str) -> Logger:
    """Return a structured logger for a module.

    Args:
        name: Usually `__name__` of the calling module.

    Returns:
        A `Logger` writing through the standard-library logger of that name.
    """
    return Logger(logging.getLogger(name))
