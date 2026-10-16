"""The hardware check: probe this machine, place it in a tier, and pick a model (catalog 8).

Tiers follow blueprint 20.3. The reasoner recommended is always an installed Ollama model that
can call tools (the planner needs them), the largest that fits both the tier's size limit (larger
models answer too slowly for voice on that hardware) and half of the free memory; on a tie the
model already configured wins, so a working setup is not churned. Nothing is downloaded and
nothing is changed unless `apply_default_model` is asked to.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

GIB: Final = 1024**3
KIB_PER_GIB: Final = 1024**2
STANDARD_RAM_GB: Final = 14.0
"""A 16 GB machine reports about 15.4 GiB to Linux; anything this large is a 16 GB machine."""
FLOOR_RAM_GB: Final = 7.0
ENTHUSIAST_RAM_GB: Final = 30.0
ENTHUSIAST_VRAM_GB: Final = 8.0
DISCRETE_VRAM_GB: Final = 2.0
"""An AMD device with less VRAM than this is an integrated part sharing system memory."""
_CPU_MODEL_LIMIT_GB: Final = {"floor": 2.0, "standard": 3.0, "enthusiast": 8.0}
_VENDORS: Final = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}
_CARD: Final = re.compile(r"^card\d+$")
_DEFAULT_MODEL_LINE: Final = re.compile(r"^(default_model:[ \t]*(?:&\w+[ \t]+)?)(\S+)[ \t]*$", re.M)
_MODEL_ID: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,199}$")


class GpuKind(StrEnum):
    """What graphics hardware the machine has."""

    NONE = "none"
    INTEGRATED = "integrated"
    DISCRETE = "discrete"


class Tier(StrEnum):
    """Blueprint 20.3 hardware tiers."""

    BELOW_FLOOR = "below_floor"
    FLOOR = "floor"
    STANDARD = "standard"
    ENTHUSIAST = "enthusiast"


@dataclass(frozen=True, slots=True)
class HardwareProfile:
    """What the probe found."""

    cpu_cores: int
    avx2: bool
    ram_total_gb: float
    ram_available_gb: float
    gpu: GpuKind
    vram_gb: float | None
    disk_free_gb: float


@dataclass(frozen=True, slots=True)
class InstalledModel:
    """A model installed in Ollama: its size on disk and whether it can call tools."""

    name: str
    size_gb: float
    tools: bool


@dataclass(frozen=True, slots=True)
class Recommendation:
    """The models that suit this machine, and why."""

    tier: Tier
    reasoner: str | None
    speech: str
    reason: str


def parse_meminfo(text: str) -> tuple[float, float]:
    """Return total and available memory in GiB from `/proc/meminfo`.

    Raises:
        ValueError: A field is missing.
    """
    fields = dict(re.findall(r"^(\w+):\s+(\d+) kB$", text, re.M))
    return int(fields["MemTotal"]) / KIB_PER_GIB, int(fields["MemAvailable"]) / KIB_PER_GIB


def parse_cpuinfo(text: str) -> bool:
    """Return whether the CPU has AVX2, which fast local inference relies on."""
    return re.search(r"^flags\s*:.*\bavx2\b", text, re.M) is not None


def detect_gpu(
    drm: Path, *, nvidia_vram: Callable[[], float | None]
) -> tuple[GpuKind, float | None]:
    """Return the best graphics device under `/sys/class/drm` and its VRAM in GiB."""
    best: tuple[GpuKind, float | None] = (GpuKind.NONE, None)
    cards = sorted(p for p in drm.iterdir() if _CARD.match(p.name)) if drm.is_dir() else []
    for card in cards:
        try:
            vendor = _VENDORS.get((card / "device" / "vendor").read_text().strip(), "")
        except OSError:
            continue
        found = _classify_card(card, vendor, nvidia_vram)
        if found[0] is GpuKind.DISCRETE or best[0] is GpuKind.NONE:
            best = found
    return best


def _classify_card(
    card: Path, vendor: str, nvidia_vram: Callable[[], float | None]
) -> tuple[GpuKind, float | None]:
    if vendor == "nvidia":
        return GpuKind.DISCRETE, nvidia_vram()
    if vendor == "amd":
        try:
            vram = int((card / "device" / "mem_info_vram_total").read_text()) / GIB
        except (OSError, ValueError):
            return GpuKind.INTEGRATED, None
        kind = GpuKind.DISCRETE if vram >= DISCRETE_VRAM_GB else GpuKind.INTEGRATED
        return kind, vram if kind is GpuKind.DISCRETE else None
    return (GpuKind.INTEGRATED, None) if vendor else (GpuKind.NONE, None)


def probe(
    *,
    data_dir: Path,
    nvidia_vram: Callable[[], float | None],
    proc: Path = Path("/proc"),
    drm: Path = Path("/sys/class/drm"),
    cpu_count: Callable[[], int | None] = lambda: None,
) -> HardwareProfile:
    """Read this machine's CPU, memory, graphics and free disk (Linux). Blocking.

    Raises:
        OSError: `/proc` cannot be read.
        ValueError: `/proc/meminfo` lacks a field.
    """
    total, available = parse_meminfo((proc / "meminfo").read_text())
    gpu, vram = detect_gpu(drm, nvidia_vram=nvidia_vram)
    usage = shutil.disk_usage(data_dir if data_dir.exists() else data_dir.parent)
    return HardwareProfile(
        cpu_cores=cpu_count() or 1,
        avx2=parse_cpuinfo((proc / "cpuinfo").read_text()),
        ram_total_gb=total,
        ram_available_gb=available,
        gpu=gpu,
        vram_gb=vram,
        disk_free_gb=usage.free / GIB,
    )


def classify(profile: HardwareProfile) -> Tier:
    """Place `profile` in a blueprint tier."""
    discrete = profile.gpu is GpuKind.DISCRETE and (profile.vram_gb or 0) >= ENTHUSIAST_VRAM_GB
    if discrete or profile.ram_total_gb >= ENTHUSIAST_RAM_GB:
        return Tier.ENTHUSIAST
    if profile.ram_total_gb >= STANDARD_RAM_GB:
        return Tier.STANDARD
    if profile.ram_total_gb >= FLOOR_RAM_GB:
        return Tier.FLOOR
    return Tier.BELOW_FLOOR


def recommend(
    profile: HardwareProfile, installed: Sequence[InstalledModel], *, current: str | None
) -> Recommendation:
    """Choose the planner model and speech-to-text model that suit `profile`."""
    tier = classify(profile)
    budget = _budget_gb(profile, tier)
    fitting = [m for m in installed if m.tools and m.size_gb <= budget]
    speech = (
        "moonshine-base-en-int8"
        if tier in {Tier.FLOOR, Tier.BELOW_FLOOR}
        else "whisper-small-en-int8"
    )
    if not fitting:
        return Recommendation(
            tier,
            None,
            speech,
            f"No installed model that can call tools fits in {budget:.1f} GB; "
            "try `ollama pull qwen2.5:1.5b-instruct`.",
        )
    # Sizes within 0.1 GB are a tie (the same base model, repackaged); the configured one wins.
    best = max(fitting, key=lambda m: (round(m.size_gb, 1), m.name == current, m.name))
    why = "it is already configured and" if best.name == current else "it"
    return Recommendation(
        tier,
        best.name,
        speech,
        f"Chosen because {why} is the largest tool-calling model within {budget:.1f} GB.",
    )


def _budget_gb(profile: HardwareProfile, tier: Tier) -> float:
    """The largest model size this machine runs well: VRAM on a GPU, else a CPU limit."""
    if profile.gpu is GpuKind.DISCRETE and profile.vram_gb:
        return profile.vram_gb * 0.9
    limit = _CPU_MODEL_LIMIT_GB.get(tier.value, _CPU_MODEL_LIMIT_GB["floor"])
    return min(limit, profile.ram_available_gb / 2)


def apply_default_model(models_yaml: str, model: str) -> tuple[str, str]:
    """Return `models_yaml` with its `default_model` set to `model`, and the previous value.

    Only that line changes, so comments, anchors and every other setting stay as they are.

    Raises:
        ValueError: `model` is not a plain model id, or the file does not have exactly one
            `default_model` line.
    """
    if not _MODEL_ID.match(model):
        raise ValueError("that is not a plain model id")
    matches = list(_DEFAULT_MODEL_LINE.finditer(models_yaml))
    if len(matches) != 1:
        raise ValueError("config/models.yaml must have exactly one default_model line")
    found = matches[0]
    updated = models_yaml[: found.start(2)] + model + models_yaml[found.end(2) :]
    return updated, found.group(2)
