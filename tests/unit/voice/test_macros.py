"""Voice macro loading and matching."""

from __future__ import annotations

from pathlib import Path

import pytest

from orvane.voice.macros import MacroConfigError, VoiceMacro, load_voice_macros, match_macro


def test_match_macro_finds_trigger() -> None:
    macros = (VoiceMacro(id="standup", trigger="run my standup routine", steps=("open firefox",)),)
    assert match_macro("please run my standup routine now", macros) is macros[0]
    assert match_macro("hello", macros) is None


def test_load_voice_macros_from_repo_config() -> None:
    path = Path("config/voice-macros.yaml")
    macros = load_voice_macros(path)
    assert any(macro.id == "standup" for macro in macros)


def test_load_rejects_missing(tmp_path: Path) -> None:
    with pytest.raises(MacroConfigError):
        load_voice_macros(tmp_path / "missing.yaml")
