"""Shows tier 3 approval codes on the daemon's own terminal (ADR 0022).

This terminal is the out-of-band channel of the second factor: the code shown here is never in an
API response, a log or the Ledger, so a client, channel or model that can ask for an action cannot
also approve it. Without a terminal there is nowhere safe to show the code, so the card is logged
without it and the action cannot be approved, which fails safe.
"""

from __future__ import annotations

from typing import Final, TextIO, final

from orvane.common.log import get_logger
from orvane.glassbox.approvals import ApprovalCard

_log = get_logger(__name__)
_RULE: Final = "─" * 60


@final
class TerminalCodeDisplay:
    """A `CodeDisplay` that prints the card and its code on an interactive terminal."""

    def __init__(self, stream: TextIO) -> None:
        """Print to `stream`, if and only if it is a terminal."""
        self._stream = stream

    def show(self, card: ApprovalCard, code: str) -> None:
        """Print `card` and `code`; the code goes nowhere else (see `CodeDisplay.show`)."""
        if not self._stream.isatty():
            _log.warning("approval.code_unshowable", approval=card.approval, tool=card.tool)
            return
        self._stream.write(
            f"\n{_RULE}\n"
            f"  Approval needed: {card.summary}\n"
            f"  {card.consequence}\n\n"
            f"  Code: {code}\n"
            f"  To approve, type:  orvane approve {card.approval}\n"
            f"{_RULE}\n"
        )
        self._stream.flush()
