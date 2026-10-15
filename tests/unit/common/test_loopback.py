"""Loopback server refuses non-loopback bind addresses."""

import pytest

from orvane.common.loopback import LoopbackError, LoopbackServer


async def _noop_handler(_request: object) -> object:
    raise NotImplementedError


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.1", "example.com"])  # noqa: S104
def test_non_loopback_bind_is_rejected(host: str) -> None:
    with pytest.raises(LoopbackError):
        LoopbackServer(host, 8741, _noop_handler)  # type: ignore[arg-type]


def test_loopback_bind_is_allowed() -> None:
    LoopbackServer("127.0.0.1", 8741, _noop_handler)  # type: ignore[arg-type]
