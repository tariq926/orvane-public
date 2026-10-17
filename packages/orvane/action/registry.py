"""Load manifests and bind each tool id to its handler and postcondition."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from importlib.resources import files
from typing import Protocol, final

from orvane.action.builtins import BuiltinTools
from orvane.action.errors import (
    ExecutionError,
    InvalidArgumentsError,
    ManifestError,
    UnknownToolError,
)
from orvane.action.manifest import ToolManifest
from orvane.action.ports import ProcessProbe
from orvane.action.postconditions import Postcondition, Sleep, phase1_postconditions
from orvane.action.types import Args, ToolEffect, ToolInvocation
from orvane.action.typing import DesktopTextTyper, TextTyper, parse_type_text_args
from orvane.common.documents import load_document

Handler = Callable[[Args], Awaitable[ToolEffect]]
Admission = Callable[[Args], Awaitable[None]]
"""Checks that arguments could run at all, without side effects; raises `ExecutionError` if not."""


class ToolHandler(Protocol):
    """Async handler for one tool id."""

    async def __call__(self, args: Args) -> ToolEffect:
        """Run the tool."""
        ...


@final
class ToolRegistry:
    """Immutable registry of manifests, handlers and postconditions."""

    def __init__(
        self,
        manifests: Sequence[ToolManifest],
        handlers: Mapping[str, ToolHandler],
        postconditions: Mapping[str, Postcondition],
        admissions: Mapping[str, Admission],
    ) -> None:
        """Bind every manifest to exactly one handler, postcondition and admission check.

        A tool without an executable postcondition could report success it never checked, and
        one without an admission check could put an impossible request in front of the user
        for approval, so the registry refuses both here rather than at run time (AGENTS.md
        invariant 3).

        Raises:
            ValueError: Ids repeat, or a manifest lacks a handler, postcondition or admission
                check, or one exists without a manifest.
        """
        ids = {manifest.id for manifest in manifests}
        if len(ids) != len(manifests):
            raise ValueError("tool ids must be unique")
        _require_exactly(ids, set(handlers), "handlers")
        _require_exactly(ids, set(postconditions), "postconditions")
        _require_exactly(ids, set(admissions), "admissions")
        self._manifests: Mapping[str, ToolManifest] = {m.id: m for m in manifests}
        self._handlers = dict(handlers)
        self._postconditions = dict(postconditions)
        self._admissions = dict(admissions)

    def manifest(self, tool_id: str) -> ToolManifest:
        """Return the manifest for `tool_id`.

        Raises:
            UnknownToolError: If the tool is not registered.
        """
        try:
            return self._manifests[tool_id]
        except KeyError as err:
            raise UnknownToolError(f"unknown tool: {tool_id}") from err

    def handler(self, tool_id: str) -> ToolHandler:
        """Return the handler for `tool_id`.

        Raises:
            UnknownToolError: If the tool is not registered.
        """
        try:
            return self._handlers[tool_id]
        except KeyError as err:
            raise UnknownToolError(f"unknown tool: {tool_id}") from err

    def postcondition(self, tool_id: str) -> Postcondition:
        """Return the postcondition for `tool_id`.

        Raises:
            UnknownToolError: If the tool is not registered.
        """
        try:
            return self._postconditions[tool_id]
        except KeyError as err:
            raise UnknownToolError(f"unknown tool: {tool_id}") from err

    def admission(self, tool_id: str) -> Admission:
        """Return the admission check for `tool_id`.

        Raises:
            UnknownToolError: If the tool is not registered.
        """
        try:
            return self._admissions[tool_id]
        except KeyError as err:
            raise UnknownToolError(f"unknown tool: {tool_id}") from err

    async def admit(self, invocation: ToolInvocation) -> None:
        """Refuse `invocation` if its arguments could never run; touch nothing either way.

        Raises:
            UnknownToolError: If the tool is not registered.
            InvalidArgumentsError: The arguments are malformed or reach outside what the tool
                may touch.
        """
        check = self.admission(invocation.tool)
        try:
            await check(invocation.args)
        except ExecutionError as err:
            raise InvalidArgumentsError("these arguments can never run") from err

    @property
    def tool_ids(self) -> frozenset[str]:
        """Public tool ids (those with manifests)."""
        return frozenset(self._manifests)


def _require_exactly(ids: set[str], bound: set[str], what: str) -> None:
    missing = ids - bound
    if missing:
        raise ValueError(f"{what} missing for {sorted(missing)}")
    extra = bound - ids
    if extra:
        raise ValueError(f"{what} without manifests: {sorted(extra)}")


def load_manifests() -> tuple[ToolManifest, ...]:
    """Load shipped tool manifests from `orvane/action/manifests/`.

    Raises:
        ManifestError: If any manifest is invalid.
    """
    root = files("orvane.action").joinpath("manifests")
    manifests: list[ToolManifest] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.name.endswith((".yaml", ".yml")):
            document = load_document(entry.read_text(encoding="utf-8"), source=entry.name)
            manifests.append(ToolManifest.from_document(document, source=entry.name))
    if not manifests:
        raise ManifestError("no tool manifests found")
    return tuple(manifests)


def build_registry(
    builtins: BuiltinTools,
    *,
    processes: ProcessProbe,
    typer: TextTyper | None = None,
    sleep: Sleep = asyncio.sleep,
) -> ToolRegistry:
    """Register Phase 1 tools, Dictate Anywhere typing, and compensating handlers.

    Args:
        builtins: The tool handlers, bound to their OS ports.
        processes: Reads running processes, to confirm that an opened app is running.
        typer: Types dictated text; the desktop typer by default.
        sleep: Waits between looks for a starting app; replaced in tests.
    """
    text_typer = typer if typer is not None else DesktopTextTyper()

    async def system_type_text(
        args: Args,
    ) -> ToolEffect:
        parsed = parse_type_text_args(args)
        await text_typer.type_text(parsed.text)
        return ToolEffect({"chars": len(parsed.text)})

    handlers: dict[str, ToolHandler] = {
        "files.create_folder": builtins.files_create_folder,
        "files.remove_empty_folder": builtins.files_remove_empty_folder,
        "files.move": builtins.files_move,
        "system.set_volume": builtins.system_set_volume,
        "apps.open": builtins.apps_open,
        "notes.create": builtins.notes_create,
        "notes.trash": builtins.notes_trash,
        "files.delete": builtins.files_delete,
        "files.release": builtins.files_release,
        "files.purge": builtins.files_purge,
        "system.type_text": system_type_text,
    }

    async def admit_type_text(args: Args) -> None:
        parse_type_text_args(args)

    postconditions = phase1_postconditions(
        home=builtins.home, volume=builtins.volume, processes=processes, sleep=sleep
    )
    admissions = {**builtins.admissions(), "system.type_text": admit_type_text}
    return ToolRegistry(load_manifests(), handlers, postconditions, admissions)
