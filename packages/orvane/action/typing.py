"""Type text into the focused application (Dictate Anywhere, blueprint feature 19).

Uses `wtype` on Wayland when available, otherwise `xdotool type` on X11. Never shells out with
`shell=True`. The hotkey dictate path types from the audio process (the key is the authorization).
The `system.type_text` tool is risk 2 / R3 and needs on-screen confirmation when invoked by voice.
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Sequence
from typing import Final, Protocol, final

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from orvane.action.errors import ExecutionError
from orvane.action.types import Args

MAX_TYPED_CHARS: Final = 8_000
WTYPE_TIMEOUT_S: Final = 30.0


class TypeTextArgs(BaseModel):
    """Arguments for `system.type_text`."""

    model_config = ConfigDict(extra="forbid", strict=True)

    text: str = Field(min_length=1, max_length=MAX_TYPED_CHARS)


class TextTyper(Protocol):
    """Delivers keystrokes to the focused window."""

    async def type_text(self, text: str) -> None:
        """Type `text` into the focused application.

        Raises:
            ExecutionError: No typer is available, or typing failed.
        """
        ...


@final
class DesktopTextTyper:
    """Prefer `wtype`, then `xdotool`; refuse when neither is installed."""

    async def type_text(self, text: str) -> None:
        """Type `text` via the first available tool."""
        if "\x00" in text:
            raise ExecutionError("typed text must not contain NUL")
        wtype = shutil.which("wtype")
        if wtype is not None:
            await _run((wtype, "--", text), label="wtype")
            return
        xdotool = shutil.which("xdotool")
        if xdotool is not None:
            await _run((xdotool, "type", "--clearmodifiers", "--", text), label="xdotool")
            return
        raise ExecutionError("neither wtype nor xdotool is installed for dictate anywhere")


async def _run(argv: Sequence[str], *, label: str) -> None:
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as err:
        raise ExecutionError(f"{label} could not be started") from err
    try:
        async with asyncio.timeout(WTYPE_TIMEOUT_S):
            code = await process.wait()
    except TimeoutError as err:
        process.kill()
        await process.wait()
        raise ExecutionError(f"{label} timed out") from err
    if code != 0:
        raise ExecutionError(f"{label} failed")


def parse_type_text_args(args: Args) -> TypeTextArgs:
    """Validate tool args for `system.type_text`.

    Raises:
        ExecutionError: The args are not a valid type-text request.
    """
    try:
        return TypeTextArgs.model_validate(dict(args))
    except ValidationError as err:
        raise ExecutionError("type text arguments are invalid") from err
