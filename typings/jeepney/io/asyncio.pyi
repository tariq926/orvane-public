# Type stub for jeepney.io.asyncio (MIT). Checked against jeepney 0.9.0.

import asyncio
from types import TracebackType
from typing import Self

from jeepney import MatchRule, Message

class FilterHandle:
    def __enter__(self) -> asyncio.Queue[Message]: ...
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...

class DBusRouter:
    @property
    def unique_name(self) -> str: ...
    async def send_and_get_reply(self, message: Message) -> Message: ...
    def filter(
        self,
        rule: MatchRule,
        *,
        queue: asyncio.Queue[Message] | None = None,
        bufsize: int = 1,
    ) -> FilterHandle: ...
    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool: ...

class open_dbus_router:
    def __init__(self, bus: str = "SESSION", enable_fds: bool = False) -> None: ...
    async def __aenter__(self) -> DBusRouter: ...
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...
