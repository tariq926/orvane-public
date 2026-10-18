"""ToolSpec definitions offered to the reasoner (Phase 1 public tools)."""

from __future__ import annotations

from typing import Final

from orvane.action.registry import ToolRegistry
from orvane.cognition.messages import ToolSpec
from orvane.glassbox.public_tools import PUBLIC_TOOLS

_OBJECT: Final = {"type": "object"}


def public_tool_specs(registry: ToolRegistry) -> tuple[ToolSpec, ...]:
    """Build model-facing tool declarations for every public Phase 1 tool."""
    specs: list[ToolSpec] = []
    for tool_id in sorted(PUBLIC_TOOLS):
        manifest = registry.manifest(tool_id)
        specs.append(
            ToolSpec(
                name=tool_id,
                description=manifest.description,
                parameters=parameters_for(tool_id),
            )
        )
    return tuple(specs)


def parameters_for(tool_id: str) -> dict[str, object]:  # noqa: PLR0911 - one schema per tool
    """The JSON schema of `tool_id`'s arguments, as the model is shown them."""
    if tool_id == "files.create_folder":
        return {
            **_OBJECT,
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        }
    if tool_id == "files.delete":
        return {
            **_OBJECT,
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        }
    if tool_id == "files.move":
        return {
            **_OBJECT,
            "properties": {
                "source": {"type": "string"},
                "destination": {"type": "string"},
            },
            "required": ["source", "destination"],
            "additionalProperties": False,
        }
    if tool_id == "system.set_volume":
        return {
            **_OBJECT,
            "properties": {
                "level": {"type": "integer", "minimum": 0, "maximum": 100},
                "delta": {"type": "integer", "minimum": -100, "maximum": 100},
                "muted": {"type": "boolean"},
            },
            "additionalProperties": False,
        }
    if tool_id == "apps.open":
        return {
            **_OBJECT,
            "properties": {
                "app_id": {
                    "type": "string",
                    "description": "The app's name as the user said it, such as VLC or files",
                }
            },
            "required": ["app_id"],
            "additionalProperties": False,
        }
    if tool_id == "apps.close":
        return {
            **_OBJECT,
            "properties": {
                "app_id": {
                    "type": "string",
                    "description": "The app's name as the user said it, such as VLC",
                }
            },
            "required": ["app_id"],
            "additionalProperties": False,
        }
    if tool_id == "notes.create":
        return {
            **_OBJECT,
            "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
            "required": ["title", "body"],
            "additionalProperties": False,
        }
    if tool_id == "system.type_text":
        return {
            **_OBJECT,
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
            "additionalProperties": False,
        }
    return {**_OBJECT, "properties": {}, "additionalProperties": False}
