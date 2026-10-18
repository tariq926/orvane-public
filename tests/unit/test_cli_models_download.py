"""`orvane models download` and `verify`: which models they fetch and check (U20)."""

from __future__ import annotations

from pathlib import Path

from fakes.model_files import ONNX_BYTES, manifest_of, pin

from orvane.models.manifest import ModelManifest
from orvane.models.store import ModelStore
from orvane_cli.main import models_to_download, models_to_verify


def _manifest() -> ModelManifest:
    required = manifest_of(pin("a.onnx", ONNX_BYTES), model_id="voice").models[0]
    extra = manifest_of(pin("b.onnx", ONNX_BYTES), model_id="big-recognizer").models[0]
    return ModelManifest(version=1, models=(required, extra.model_copy(update={"optional": True})))


def test_a_bare_download_fetches_every_model_except_the_optional_ones() -> None:
    assert models_to_download(_manifest(), []) == ["voice"]


def test_an_optional_model_is_fetched_when_named() -> None:
    assert models_to_download(_manifest(), ["big-recognizer"]) == ["big-recognizer"]


def test_a_bare_verify_checks_an_optional_model_only_once_it_is_installed(tmp_path: Path) -> None:
    root = tmp_path / "models"
    root.mkdir(mode=0o700)
    store = ModelStore(root, _manifest())

    before = models_to_verify(store, [])
    (root / "big-recognizer").mkdir(mode=0o700)
    after = models_to_verify(store, [])

    assert before == ["voice"]
    assert after == ["voice", "big-recognizer"]
    assert models_to_verify(store, ["big-recognizer"]) == ["big-recognizer"]
