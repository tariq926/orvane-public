"""Pinning the runtime's models by digest: what is configured, what Ollama has, what changed."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from orvane.glassbox.egress_gate import Purpose, client
from orvane.models.runtime_pins import (
    RuntimePin,
    RuntimePins,
    configured_models,
    licence_from_text,
    load_runtime_pins,
    pin_models,
    runtime_digests,
    write_runtime_pins,
)

DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
CONFIG = Path(__file__).resolve().parents[3] / "config"


def _ollama(models: dict[str, str], licences: dict[str, str] | None = None) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            tags = [{"name": name, "digest": digest} for name, digest in models.items()]
            return httpx.Response(200, json={"models": tags})
        if request.url.path == "/api/show":
            name = json.loads(request.content)["model"]
            return httpx.Response(200, json={"license": (licences or {}).get(name, "")})
        return httpx.Response(404)

    return httpx.MockTransport(answer)


def _client(transport: httpx.MockTransport) -> httpx.Client:
    return client(Purpose.LOCAL_MODEL, base_url="http://127.0.0.1:11434", transport=transport)


def test_the_configured_models_are_the_default_and_every_enabled_tier() -> None:
    from orvane.cognition.tiers import load_models_config

    models = configured_models(load_models_config(CONFIG / "models.yaml"))

    assert models == frozenset({"huihui_ai/qwen3-abliterated:4b-instruct-2507-q4_K_M"})


def test_digests_are_read_from_the_local_runtime() -> None:
    with _client(_ollama({"m:1": DIGEST_A})) as ollama:
        assert runtime_digests(ollama) == {"m:1": f"sha256:{DIGEST_A}"}


@pytest.mark.parametrize(
    ("text", "licence"),
    [
        (
            "                                 Apache License\n   Version 2.0, January 2004",
            "Apache-2.0",
        ),
        ("MIT License\n\nCopyright (c) 2024", "MIT"),
        ("LLAMA 3.1 COMMUNITY LICENSE AGREEMENT", "Llama-3.1"),
        ("Gemma Terms of Use", "Gemma"),
        ("Tongyi Qianwen LICENSE AGREEMENT", "Qwen"),
        ("GNU GENERAL PUBLIC LICENSE Version 3", "GPL-3.0"),
        ("", "unknown"),
        ("Some bespoke terms", "unknown"),
    ],
)
def test_licences_are_recognised_from_their_text(text: str, licence: str) -> None:
    assert licence_from_text(text) == licence


def test_pinning_records_each_configured_model_and_reports_changes() -> None:
    previous = RuntimePins(
        models=(RuntimePin(name="m:1", digest=f"sha256:{DIGEST_A}", license="MIT"),)
    )
    transport = _ollama(
        {"m:1": DIGEST_B, "m:2": DIGEST_A}, {"m:1": "MIT License", "m:2": "Apache License 2.0"}
    )

    with _client(transport) as ollama:
        pins, changes = pin_models(ollama, frozenset({"m:1", "m:2", "missing:3"}), previous)

    assert pins.digest_of("m:1") == f"sha256:{DIGEST_B}"
    assert pins.digest_of("m:2") == f"sha256:{DIGEST_A}"
    assert pins.digest_of("missing:3") is None
    assert changes == (
        "m:1: digest changed",
        "m:2: pinned",
        "missing:3: not installed, not pinned",
    )


def test_pins_round_trip_through_their_file(tmp_path: Path) -> None:
    path = tmp_path / "runtime-pins.yaml"
    pins = RuntimePins(models=(RuntimePin(name="m:1", digest=f"sha256:{DIGEST_A}", license="MIT"),))

    write_runtime_pins(path, pins)

    assert load_runtime_pins(path) == pins
    assert path.read_text().startswith("# Written by `orvane models pin`")


def test_a_missing_pins_file_pins_nothing(tmp_path: Path) -> None:
    assert load_runtime_pins(tmp_path / "absent.yaml") == RuntimePins(models=())


@pytest.mark.parametrize(
    "models",
    [
        [{"name": "m", "digest": "sha256:xyz", "license": "MIT"}],
        [{"name": "m", "digest": f"md5:{DIGEST_A}", "license": "MIT"}],
        [
            {"name": "m", "digest": f"sha256:{DIGEST_A}", "license": "MIT"},
            {"name": "m", "digest": f"sha256:{DIGEST_B}", "license": "MIT"},
        ],
    ],
)
def test_malformed_pins_are_refused(models: list[dict[str, str]], tmp_path: Path) -> None:
    path = tmp_path / "runtime-pins.yaml"
    path.write_text(json.dumps({"version": 1, "models": models}))

    with pytest.raises(ValueError, match="runtime-pins"):
        load_runtime_pins(path)
