"""Make untrusted text safe to show or say: secrets shielded, terminal controls neutralised."""

from __future__ import annotations

import unicodedata

from orvane.common.secrets_shield import shield


def displayable(text: str) -> str:
    """Shield secrets and replace control and format characters, so `text` can only show.

    Line breaks and tabs become spaces; any other control or format character (terminal
    escapes, bidirectional overrides, zero-width characters) becomes `?`.
    """
    return "".join(
        " " if char in "\n\r\t" else "?" if unicodedata.category(char) in {"Cc", "Cf"} else char
        for char in shield(text)
    ).strip()
