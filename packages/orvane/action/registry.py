"""Load manifests and map tool ids to handlers."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from importlib.resources import files
from typing import Protocol, final

from orvane.action.builtins import BuiltinTools
from orvane.action.errors import ManifestError, UnknownToolError
from orvane.action.manifest import ToolManifest
from orvane.action.types import Args, ToolInvocation
from orvane.action.typing import DesktopTextTyper, TextTyper, parse_type_text_args
from orvane.common.documents import load_document

Handler = Callable[[Args], Awaitable[tuple[dict[str, object], ToolInvocation | None]]]


class ToolHandler(Protocol):
    """Async handler for one tool id."""

    async def __call__(self, args: Args) -> tuple[dict[str, object], ToolInvocation | None]:
        """Run the tool."""
        ...


@final
class ToolRegistry:
    """Immutable registry of manifests and handlers."""

    def __init__(
        self,
        manifests: Sequence[ToolManifest],
        handlers: Mapping[str, ToolHandler],
    ) -> None:
        """Bind manifests to handlers; every manifest must have exactly one handler."""
        if len({manifest.id for manifest in manifests}) != len(manifests):
            raise ValueError("tool ids must be unique")
        missing = {manifest.id for manifest in manifests} - set(handlers)
        if missing:
            raise ValueError(f"handlers missing for {sorted(missing)}")
        extra = set(handlers) - {manifest.id for manifest in manifests}
        if extra:
            raise ValueError(f"handlers without manifests: {sorted(extra)}")
        self._manifests: Mapping[str, ToolManifest] = {m.id: m for m in manifests}
        self._handlers = dict(handlers)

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

    @property
    def tool_ids(self) -> frozenset[str]:
        """Public tool ids (those with manifests)."""
        return frozenset(self._manifests)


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


def build_registry(builtins: BuiltinTools, *, typer: TextTyper | None = None) -> ToolRegistry:
    """Register Phase 1 tools, Dictate Anywhere typing, and compensating handlers."""
    text_typer = typer if typer is not None else DesktopTextTyper()

    async def system_type_text(
        args: Args,
    ) -> tuple[dict[str, object], ToolInvocation | None]:
        parsed = parse_type_text_args(args)
        await text_typer.type_text(parsed.text)
        return {"chars": len(parsed.text)}, None

    handlers: dict[str, ToolHandler] = {
        "files.create_folder": builtins.files_create_folder,
        "files.remove_empty_folder": builtins.files_remove_empty_folder,
        "files.move": builtins.files_move,
        "system.set_volume": builtins.system_set_volume,
        "apps.open": builtins.apps_open,
        "notes.create": builtins.notes_create,
        "system.type_text": system_type_text,
    }
    manifests = load_manifests()
    return ToolRegistry(manifests, handlers)
