"""The hardware check: what this machine is, which tier, and which installed model suits it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from orvane.models.hardware import (
    GpuKind,
    HardwareProfile,
    InstalledModel,
    Tier,
    apply_default_model,
    classify,
    detect_gpu,
    parse_cpuinfo,
    parse_meminfo,
    recommend,
)

GIB = 1024**3
THIS_LAPTOP = HardwareProfile(
    cpu_cores=8,
    avx2=True,
    ram_total_gb=15.4,
    ram_available_gb=8.4,
    gpu=GpuKind.INTEGRATED,
    vram_gb=None,
    disk_free_gb=120.0,
)
INSTALLED = (
    InstalledModel("huihui_ai/qwen3-abliterated:4b-instruct-2507-q4_K_M", 2.33, tools=True),
    InstalledModel("riq-agent:latest", 2.3301, tools=True),  # a few bytes larger: still a tie
    InstalledModel("qwen2.5:3b-instruct-q4_K_M", 1.8, tools=True),
    InstalledModel("dolphincoder:7b", 3.94, tools=False),
    InstalledModel("huihui_ai/dolphin3-abliterated:8b-llama3.1-q4_K_M", 4.58, tools=False),
)
CURRENT = "huihui_ai/qwen3-abliterated:4b-instruct-2507-q4_K_M"


def test_memory_is_read_from_meminfo() -> None:
    text = "MemTotal:       16155720 kB\nMemFree: 1 kB\nMemAvailable:    8798368 kB\n"

    total, available = parse_meminfo(text)

    assert total == pytest.approx(15.41, abs=0.01)
    assert available == pytest.approx(8.39, abs=0.01)


def test_avx2_is_read_from_cpuinfo() -> None:
    assert parse_cpuinfo("flags\t\t: fpu sse2 avx avx2 fma\n")
    assert not parse_cpuinfo("flags\t\t: fpu sse2 avx\n")


def _card(root: Path, name: str, vendor: str, vram: int | None = None) -> None:
    device = root / name / "device"
    device.mkdir(parents=True)
    (device / "vendor").write_text(vendor + "\n")
    if vram is not None:
        (device / "mem_info_vram_total").write_text(str(vram))


def test_an_intel_card_is_integrated_and_connectors_are_ignored(tmp_path: Path) -> None:
    _card(tmp_path, "card0", "0x8086")
    _card(tmp_path, "card0-DP-1", "")

    assert detect_gpu(tmp_path, nvidia_vram=lambda: None) == (GpuKind.INTEGRATED, None)


def test_an_nvidia_card_is_discrete_with_its_vram(tmp_path: Path) -> None:
    _card(tmp_path, "card1", "0x10de")

    assert detect_gpu(tmp_path, nvidia_vram=lambda: 12.0) == (GpuKind.DISCRETE, 12.0)


@pytest.mark.parametrize(
    ("vram", "kind"), [(8 * GIB, GpuKind.DISCRETE), (512 * 2**20, GpuKind.INTEGRATED)]
)
def test_an_amd_card_is_discrete_only_with_real_vram(
    tmp_path: Path, vram: int, kind: GpuKind
) -> None:
    _card(tmp_path, "card0", "0x1002", vram)

    assert detect_gpu(tmp_path, nvidia_vram=lambda: None)[0] is kind


def test_no_cards_means_no_gpu(tmp_path: Path) -> None:
    assert detect_gpu(tmp_path / "missing", nvidia_vram=lambda: None) == (GpuKind.NONE, None)


@pytest.mark.parametrize(
    ("changes", "tier"),
    [
        ({}, Tier.STANDARD),
        ({"ram_total_gb": 7.6}, Tier.FLOOR),
        ({"ram_total_gb": 5.8}, Tier.BELOW_FLOOR),
        ({"ram_total_gb": 31.3}, Tier.ENTHUSIAST),
        ({"gpu": GpuKind.DISCRETE, "vram_gb": 8.0}, Tier.ENTHUSIAST),
        ({"gpu": GpuKind.DISCRETE, "vram_gb": 4.0}, Tier.STANDARD),
    ],
)
def test_tiers_follow_the_blueprint(changes: dict[str, object], tier: Tier) -> None:
    assert classify(replace(THIS_LAPTOP, **changes)) is tier


def test_this_laptop_keeps_its_tool_capable_model() -> None:
    choice = recommend(THIS_LAPTOP, INSTALLED, current=CURRENT)

    assert choice.tier is Tier.STANDARD
    assert choice.reasoner == CURRENT
    assert choice.speech == "whisper-small-en-int8"


def test_a_model_that_cannot_call_tools_is_never_recommended() -> None:
    big_machine = replace(THIS_LAPTOP, gpu=GpuKind.DISCRETE, vram_gb=24.0, ram_available_gb=40.0)

    choice = recommend(big_machine, INSTALLED, current=CURRENT)

    assert choice.reasoner in {m.name for m in INSTALLED if m.tools}


def test_the_floor_tier_gets_a_smaller_model_and_moonshine() -> None:
    small = replace(THIS_LAPTOP, ram_total_gb=7.6, ram_available_gb=4.0)

    choice = recommend(small, INSTALLED, current=CURRENT)

    assert choice.reasoner == "qwen2.5:3b-instruct-q4_K_M"
    assert choice.speech == "moonshine-base-en-int8"


def test_with_nothing_that_fits_no_model_is_recommended() -> None:
    tiny = replace(THIS_LAPTOP, ram_total_gb=7.6, ram_available_gb=1.0)

    choice = recommend(tiny, INSTALLED, current=CURRENT)

    assert choice.reasoner is None
    assert "ollama pull" in choice.reason


MODELS_YAML = """backend:
  base_url: http://127.0.0.1:11434
default_model: &default old/model:4b
tiers:
  reasoner:
    model: *default
"""


def test_applying_changes_only_the_default_model_line() -> None:
    updated, previous = apply_default_model(MODELS_YAML, "qwen2.5:3b-instruct-q4_K_M")

    assert previous == "old/model:4b"
    assert updated == MODELS_YAML.replace("old/model:4b", "qwen2.5:3b-instruct-q4_K_M")


@pytest.mark.parametrize("text", ["backend: {}\n", MODELS_YAML + "default_model: again\n"])
def test_applying_refuses_a_file_without_exactly_one_default_model(text: str) -> None:
    with pytest.raises(ValueError, match="exactly one"):
        apply_default_model(text, "qwen2.5:3b-instruct-q4_K_M")


@pytest.mark.parametrize("name", ["two words", "x # comment", "line\nbreak", ""])
def test_applying_refuses_a_name_that_is_not_a_plain_model_id(name: str) -> None:
    with pytest.raises(ValueError, match="model id"):
        apply_default_model(MODELS_YAML, name)
