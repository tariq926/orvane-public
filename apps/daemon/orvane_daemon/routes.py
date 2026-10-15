"""HTTP route dispatch for the daemon API."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Final

from orvane.common.loopback import Request, Response

Handler = Callable[[Request], Awaitable[Response]]


def dispatch(handlers: dict[tuple[str, str], Handler]) -> Handler:
    """Return a handler that routes by `(method, path)`."""

    async def router(request: Request) -> Response:
        handler = handlers.get((request.method, request.path))
        if handler is None:
            return Response.json(404, {"error": "not found"})
        return await handler(request)

    return router


ROUTE_NOT_FOUND: Final = Response.json(404, {"error": "not found"})
