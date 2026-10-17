"""`orvane doctor`: what this machine is, which models suit it, and how fast they run (catalog 8).

The hardware facts and the choice are made in `orvane.models.hardware`; this module talks to the
local Ollama runtime (its loopback address from `config/models.yaml`), times the configured model
on request, and writes the choice only when asked with `--apply`.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - nvidia-smi with a fixed argv and a timeout; never a shell
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import httpx

from orvane.cognition.tiers import load_models_config
from orvane.glassbox import egress_gate
from orvane.glassbox.egress_gate import Purpose
from orvane.models.hardware import (
    HardwareProfile,
    InstalledModel,
    Recommendation,
    Tier,
    apply_default_model,
    probe,
    recommend,
)

OLLAMA_TIMEOUT_S: Final = 5.0
BENCHMARK_TIMEOUT_S: Final = 180.0
BENCHMARK_TOKENS: Final = 48
FIRST_SENTENCE_TOKENS: Final = 12
"""About how many tokens a short first spoken sentence takes."""
_PROMISES: Final = {
    Tier.BELOW_FLOOR: "Below the 8 GB floor: expect slow replies; the reflex layer still works.",
    Tier.FLOOR: "Floor tier: reflex commands under 300 ms, most commands under 1.5 s.",
    Tier.STANDARD: "Standard tier: full local voice, aiming for under 800 ms.",
    Tier.ENTHUSIAST: "Enthusiast tier: everything local, aiming for under 500 ms.",
}
_GIB: Final = 1024**3
_TARGET_S: Final = {
    Tier.BELOW_FLOOR: 1.5,
    Tier.FLOOR: 1.5,
    Tier.STANDARD: 0.8,
    Tier.ENTHUSIAST: 0.5,
}
"""Blueprint 9.1 targets from end of speech to first audio, by tier."""


@dataclass(frozen=True, slots=True)
class Speed:
    """How fast a model generated text on this machine."""

    tokens_per_s: float
    first_sentence_s: float


def nvidia_vram_gb() -> float | None:
    """Return the first NVIDIA GPU's memory in GiB from `nvidia-smi`, or None without one."""
    tool = shutil.which("nvidia-smi")
    if tool is None:
        return None
    try:
        output = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, absolute tool path, no shell
            [tool, "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=OLLAMA_TIMEOUT_S,
            check=True,
        ).stdout
        return int(output.splitlines()[0].strip()) / 1024
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def installed_models(client: httpx.Client) -> tuple[InstalledModel, ...]:
    """List the models in Ollama with their sizes and whether each can call tools.

    Raises:
        httpx.HTTPError: Ollama is not reachable or answered with an error.
    """
    tags = client.get("/api/tags").raise_for_status().json()
    found: list[InstalledModel] = []
    for model in tags.get("models", []):
        name = model.get("name")
        if not isinstance(name, str):
            continue
        shown = client.post("/api/show", json={"model": name}).raise_for_status().json()
        capabilities = shown.get("capabilities") or []
        found.append(InstalledModel(name, model.get("size", 0) / _GIB, "tools" in capabilities))
    return tuple(found)


def benchmark(client: httpx.Client, model: str) -> Speed:
    """Time `model` writing a short reply: its token rate and time to a first spoken sentence.

    Raises:
        httpx.HTTPError: Ollama is not reachable or answered with an error.
        ValueError: The reply carried no timings.
    """
    reply = (
        client.post(
            "/api/generate",
            json={
                "model": model,
                "prompt": "In two sentences, say what a desktop assistant does.",
                "stream": False,
                "options": {"num_predict": BENCHMARK_TOKENS},
            },
            timeout=BENCHMARK_TIMEOUT_S,
        )
        .raise_for_status()
        .json()
    )
    tokens, eval_ns = reply.get("eval_count"), reply.get("eval_duration")
    if not isinstance(tokens, int) or not isinstance(eval_ns, int) or not tokens or not eval_ns:
        raise ValueError("the runtime reported no timings")
    rate = tokens / (eval_ns / 1e9)
    prompt_s = (reply.get("prompt_eval_duration") or 0) / 1e9
    return Speed(rate, prompt_s + FIRST_SENTENCE_TOKENS / rate)


def report(profile: HardwareProfile, choice: Recommendation, *, current: str | None) -> str:
    """Describe the machine and the recommendation in plain lines."""
    gpu = profile.gpu.value + (f" ({profile.vram_gb:.1f} GB VRAM)" if profile.vram_gb else "")
    lines = [
        f"CPU:     {profile.cpu_cores} cores, AVX2 {'yes' if profile.avx2 else 'no'}",
        f"Memory:  {profile.ram_total_gb:.1f} GB, {profile.ram_available_gb:.1f} GB free",
        f"GPU:     {gpu}",
        f"Disk:    {profile.disk_free_gb:.0f} GB free for models",
        f"Tier:    {choice.tier.value}. {_PROMISES[choice.tier]}",
        "",
        f"Planner model:  {choice.reasoner or 'none suitable'}"
        + (" (already configured)" if choice.reasoner and choice.reasoner == current else ""),
        f"                {choice.reason}",
        f"Speech to text: {choice.speech}",
    ]
    if choice.reasoner and choice.reasoner != current:
        lines.append(f"\nConfigured now: {current}. Run `orvane doctor --apply` to switch.")
    return "\n".join(lines)


def run(*, config_dir: Path, data_dir: Path, benchmark_speed: bool, apply: bool) -> int:
    """Run the hardware check and print it; return the process exit status."""
    config = load_models_config(config_dir / "models.yaml")
    profile = probe(data_dir=data_dir, nvidia_vram=nvidia_vram_gb, cpu_count=os.cpu_count)
    current = config.default_model
    with egress_gate.client(
        Purpose.LOCAL_MODEL,
        base_url=config.backend.base_url,
        timeout=httpx.Timeout(OLLAMA_TIMEOUT_S),
    ) as client:
        try:
            installed = installed_models(client)
        except httpx.HTTPError:
            print("Ollama is not running, so no model can be recommended. Start it and retry.")
            installed = ()
        choice = recommend(profile, installed, current=current)
        print(report(profile, choice, current=current))
        if benchmark_speed:
            _print_speed(client, current, choice.tier)
    if apply:
        return _apply(config_dir / "models.yaml", choice)
    return 0


def _print_speed(client: httpx.Client, model: str, tier: Tier) -> None:
    print(f"\nTiming {model}...")
    started = time.monotonic()
    try:
        speed = benchmark(client, model)
    except (httpx.HTTPError, ValueError):
        print("The benchmark could not run: is Ollama up with that model pulled?")
        return
    print(f"Speed:   {speed.tokens_per_s:.1f} tokens/s (took {time.monotonic() - started:.1f} s)")
    print(f"Expected time to the first spoken sentence: about {speed.first_sentence_s:.1f} s")
    target = _TARGET_S[tier]
    if speed.first_sentence_s > target:
        print(
            f"That is slower than the {tier.value} tier's {target:.1f} s goal; reflex commands "
            "stay fast, and a smaller model would answer sooner."
        )


def _apply(models_yaml: Path, choice: Recommendation) -> int:
    if choice.reasoner is None:
        print("Nothing to apply: no suitable model is installed.")
        return 1
    updated, previous = apply_default_model(
        models_yaml.read_text(encoding="utf-8"), choice.reasoner
    )
    if previous == choice.reasoner:
        print("The recommended model is already configured.")
        return 0
    models_yaml.write_text(updated, encoding="utf-8")
    print(f"default_model: {previous} -> {choice.reasoner}  (edit config/models.yaml to undo)")
    return 0
