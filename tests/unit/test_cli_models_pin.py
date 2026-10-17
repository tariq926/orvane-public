"""`orvane models pin`: record the runtime's digests for the configured models (U20)."""

from __future__ import annotations

import shutil
from pathlib import Path

import httpx

from orvane.models.runtime_pins import load_runtime_pins
from orvane_cli.main import pin_runtime_models

CONFIG = Path(__file__).resolve().parents[2] / "config"
PLANNER = "huihui_ai/qwen3-abliterated:4b-instruct-2507-q4_K_M"


def _ollama(digest: str) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": PLANNER, "digest": digest}]})
        return httpx.Response(200, json={"license": "Apache License\nVersion 2.0"})

    return httpx.MockTransport(answer)


def test_pinning_writes_the_configured_models_and_says_what_changed(tmp_path: Path) -> None:
    config = tmp_path / "config"
    shutil.copytree(CONFIG, config)
    (config / "runtime-pins.yaml").unlink(missing_ok=True)

    first = pin_runtime_models(config, transport=_ollama("a" * 64))
    again = pin_runtime_models(config, transport=_ollama("a" * 64))
    updated = pin_runtime_models(config, transport=_ollama("b" * 64))

    assert first == (f"{PLANNER}: pinned",)
    assert again == (f"{PLANNER}: unchanged",)
    assert updated == (f"{PLANNER}: digest changed",)
    pins = load_runtime_pins(config / "runtime-pins.yaml")
    assert pins.digest_of(PLANNER) == f"sha256:{'b' * 64}"
    pin = pins.pin_of(PLANNER)
    assert pin is not None and pin.license == "Apache-2.0"
