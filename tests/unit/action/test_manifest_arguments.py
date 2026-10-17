"""Every tool declares where each of its arguments goes, for the flow policy (U7, invariant 3)."""

from __future__ import annotations

import pytest

from orvane.action.errors import ManifestError
from orvane.action.manifest import ToolManifest
from orvane.action.registry import load_manifests
from orvane.action.tool_specs import parameters_for
from orvane.glassbox.public_tools import PUBLIC_TOOLS
from orvane.kernel.taint import ARGUMENT_SINKS, Sink

MANIFESTS = {manifest.id: manifest for manifest in load_manifests()}
INTERNAL_ARGUMENTS = {
    "files.remove_empty_folder": {"path"},
    "files.release": {"held", "path"},
    "files.purge": {"held"},
    "notes.trash": {"path"},
}


@pytest.mark.parametrize("tool", sorted(PUBLIC_TOOLS))
def test_a_public_tool_declares_a_sink_for_exactly_the_arguments_the_model_sees(
    tool: str,
) -> None:
    properties = parameters_for(tool)["properties"]

    assert isinstance(properties, dict)
    assert set(MANIFESTS[tool].arguments) == set(properties)


@pytest.mark.parametrize(("tool", "arguments"), sorted(INTERNAL_ARGUMENTS.items()))
def test_an_internal_tool_declares_its_arguments_too(tool: str, arguments: set[str]) -> None:
    assert set(MANIFESTS[tool].arguments) == arguments


def test_every_tool_is_covered() -> None:
    assert set(MANIFESTS) == set(PUBLIC_TOOLS) | set(INTERNAL_ARGUMENTS)


def test_every_path_argument_is_declared_a_path() -> None:
    paths = {
        (tool, name)
        for tool, manifest in MANIFESTS.items()
        for name, sink in manifest.arguments.items()
        if sink is Sink.PATH
    }

    assert paths == {
        ("files.create_folder", "path"),
        ("files.remove_empty_folder", "path"),
        ("files.move", "source"),
        ("files.move", "destination"),
        ("files.delete", "path"),
        ("files.release", "held"),
        ("files.release", "path"),
        ("files.purge", "held"),
        ("notes.trash", "path"),
    }


def _manifest(arguments: object) -> dict[str, object]:
    return {
        "id": "test.tool",
        "description": "d",
        "risk": 1,
        "reversibility": "R0",
        "postcondition": "p",
        "spend": {"kind": "none"},
        "arguments": arguments,
    }


@pytest.mark.parametrize("sink", ["display", "speech", "anywhere"])
def test_an_argument_cannot_be_a_display_or_unknown_sink(sink: str) -> None:
    with pytest.raises(ManifestError):
        ToolManifest.from_document(_manifest({"x": sink}), source="test")


def test_a_manifest_without_argument_sinks_is_refused() -> None:
    document = _manifest({})
    del document["arguments"]

    with pytest.raises(ManifestError):
        ToolManifest.from_document(document, source="test")


def test_argument_sinks_are_the_closed_set() -> None:
    assert frozenset(Sink) - {Sink.DISPLAY, Sink.SPEECH} == ARGUMENT_SINKS
