"""Previews say plainly what an action will do, how reversible it is, and are safe to display."""

from __future__ import annotations

from pathlib import Path

import pytest

from orvane.action.previews import Preview, preview
from orvane.action.registry import load_manifests
from orvane.action.types import Args
from orvane.glassbox.public_tools import PUBLIC_TOOLS

MANIFESTS = {m.id: m for m in load_manifests()}
HOME = Path("/home/u")


def _preview(tool: str, args: Args) -> Preview:
    return preview(MANIFESTS[tool], args, home=HOME, hold_s=10)


@pytest.mark.parametrize(
    ("tool", "args", "summary"),
    [
        ("files.create_folder", {"path": "Plans"}, "Create the folder ~/Plans"),
        (
            "files.move",
            {"source": "a.txt", "destination": "Docs/a.txt"},
            "Move ~/a.txt to ~/Docs/a.txt",
        ),
        ("files.delete", {"path": "/home/u/thesis.pdf"}, "Delete ~/thesis.pdf for good"),
        ("system.set_volume", {"level": 30}, "Set the volume to 30%"),
        ("system.set_volume", {"delta": -10}, "Turn the volume down by 10%"),
        ("system.set_volume", {"delta": 5}, "Turn the volume up by 5%"),
        ("system.set_volume", {"muted": True}, "Mute the sound"),
        ("system.set_volume", {"muted": False}, "Unmute the sound"),
        ("apps.open", {"app_id": "firefox-esr"}, "Open firefox-esr"),
        ("notes.create", {"title": "Groceries", "body": "milk"}, 'Write the note "Groceries"'),
        ("system.type_text", {"text": "hello there"}, 'Type "hello there" into the focused window'),
    ],
)
def test_each_tool_says_what_it_will_do(tool: str, args: Args, summary: str) -> None:
    assert _preview(tool, args).summary == summary


def test_every_public_tool_has_its_own_preview() -> None:
    generic = {tool for tool in PUBLIC_TOOLS if _preview(tool, {}).summary.startswith("Run ")}

    assert generic == set()


@pytest.mark.parametrize(
    ("tool", "consequence"),
    [
        ("files.create_folder", "You can undo this."),
        ("notes.trash", "You can undo this; Orvane will compensate for it."),
        ("files.delete", "It waits 10 seconds in the Outbox, where undo cancels it."),
        ("files.purge", "This cannot be undone."),
    ],
)
def test_the_consequence_follows_the_reversibility_class(tool: str, consequence: str) -> None:
    assert _preview(tool, {"path": "x"}).consequence == consequence


def test_an_unknown_tool_still_gets_an_honest_generic_preview() -> None:
    manifest = MANIFESTS["files.purge"]

    assert preview(manifest, {"held": "/x"}, home=HOME, hold_s=10).summary == (
        "Run files.purge (Internal commit of a held delete; deletes the held path for good.)"
    )


@pytest.mark.parametrize(
    "hostile",
    [
        "evil\x1b[2J\x1b[31mDONE",  # clear the screen and recolour it
        "line one\nline two",
        "bell\x07 and \x9b CSI",
        "\x1b]0;fake title\x07",
    ],
)
def test_control_characters_never_reach_the_display(hostile: str) -> None:
    shown = _preview("notes.create", {"title": hostile, "body": "x"}).summary

    assert not any(ord(c) < 32 or 127 <= ord(c) < 160 for c in shown)


def test_long_values_are_shortened() -> None:
    shown = _preview("system.type_text", {"text": "a" * 500}).summary

    assert len(shown) < 140
    assert "…" in shown
