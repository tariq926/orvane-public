"""`orvane doctor`: installed models and their abilities from Ollama, timing, and --apply."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from orvane.models.hardware import GpuKind, HardwareProfile, Recommendation, Tier
from orvane_cli.doctor import _apply, benchmark, installed_models, report

GIB = 1024**3
PROFILE = HardwareProfile(8, True, 15.4, 8.6, GpuKind.INTEGRATED, None, 141.0)


def _ollama(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(base_url="http://127.0.0.1:11434", transport=httpx.MockTransport(handler))


def test_installed_models_carry_their_size_and_tool_ability() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            models = [{"name": "qwen", "size": 2 * GIB}, {"name": "coder", "size": GIB}]
            return httpx.Response(200, json={"models": models})
        name = json.loads(request.content)["model"]
        caps = ["completion", "tools"] if name == "qwen" else ["completion"]
        return httpx.Response(200, json={"capabilities": caps})

    with _ollama(answer) as client:
        found = installed_models(client)

    assert [(m.name, m.size_gb, m.tools) for m in found] == [
        ("qwen", 2.0, True),
        ("coder", 1.0, False),
    ]


def test_the_benchmark_turns_timings_into_speed() -> None:
    timings = {
        "eval_count": 48,
        "eval_duration": 8_000_000_000,
        "prompt_eval_duration": 1_000_000_000,
    }

    with _ollama(lambda _r: httpx.Response(200, json=timings)) as client:
        speed = benchmark(client, "qwen")

    assert speed.tokens_per_s == pytest.approx(6.0)
    assert speed.first_sentence_s == pytest.approx(1.0 + 12 / 6.0)


def test_a_benchmark_without_timings_is_an_error() -> None:
    with _ollama(lambda _r: httpx.Response(200, json={})) as client, pytest.raises(ValueError):
        benchmark(client, "qwen")


def test_the_report_says_when_a_switch_is_recommended() -> None:
    choice = Recommendation(Tier.STANDARD, "qwen2.5:3b", "whisper-small-en-int8", "Chosen because.")

    text = report(PROFILE, choice, current="other:4b")

    assert "Tier:    standard." in text
    assert "Planner model:  qwen2.5:3b" in text
    assert "Run `orvane doctor --apply` to switch." in text
    assert "--apply" not in report(PROFILE, choice, current="qwen2.5:3b")


def test_apply_writes_only_the_default_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    models = tmp_path / "models.yaml"
    models.write_text("# keep me\ndefault_model: &default old:4b\ntiers: {}\n")
    choice = Recommendation(Tier.STANDARD, "qwen2.5:3b", "whisper-small-en-int8", "why")

    assert _apply(models, choice) == 0
    assert models.read_text() == "# keep me\ndefault_model: &default qwen2.5:3b\ntiers: {}\n"
    assert "old:4b -> qwen2.5:3b" in capsys.readouterr().out
    assert _apply(models, choice) == 0  # already configured: nothing changes


def test_apply_with_nothing_suitable_changes_nothing(tmp_path: Path) -> None:
    models = tmp_path / "models.yaml"
    models.write_text("default_model: old:4b\n")

    assert _apply(models, Recommendation(Tier.FLOOR, None, "moonshine", "none")) == 1
    assert models.read_text() == "default_model: old:4b\n"
