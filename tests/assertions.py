"""Assertions shared by test suites."""

from __future__ import annotations

import traceback


def assert_unchained(error: BaseException, *secrets: str) -> None:
    """Require `error` to carry no other exception and to quote none of `secrets`.

    `raise ... from None` only hides `__context__` from tracebacks: the original exception, and
    any content it quotes, stays reachable to every handler and error reporter. A refusal that
    may hold untrusted or private content must therefore be raised outside the `except` block.
    """
    assert error.__cause__ is None
    assert error.__context__ is None
    rendered = "".join(traceback.format_exception(error))
    for secret in secrets:
        assert secret not in rendered
