"""Small, real model files and their pins, for model supply-chain tests."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from orvane.models.errors import ModelSupplyError
from orvane.models.manifest import (
    FileFormat,
    ModelEntry,
    ModelFile,
    ModelManifest,
    load_manifest,
)
from orvane.models.store import MODELS_DIRNAME, ModelStore, VerifiedModel

ONNX_BYTES = b"\x08\x08\x12\x04test" + bytes(range(64))
GGUF_BYTES = b"GGUF\x03\x00\x00\x00" + bytes(32)
SAFETENSORS_BYTES = len(b'{"a":1}').to_bytes(8, "little") + b'{"a":1}' + bytes(16)
TEXT_BYTES = b"<unk>\t0\n<s>\t1\n</s>\t2\n"
MODEL_ID = "tiny-test"
SHIPPED_MANIFEST = Path(__file__).resolve().parents[2] / "config" / "model-manifest.yaml"

_FORMATS = {
    ".onnx": FileFormat.ONNX,
    ".gguf": FileFormat.GGUF,
    ".safetensors": FileFormat.SAFETENSORS,
    ".txt": FileFormat.TEXT,
    ".json": FileFormat.TEXT,
    ".bin": FileFormat.DATA,
    "": FileFormat.DATA,
}


def pin(path: str, data: bytes, *, file_format: FileFormat | None = None) -> ModelFile:
    """Pin `data` as the file at `path`, with the format its suffix implies by default."""
    return ModelFile.model_validate_json(
        json.dumps(
            {
                "path": path,
                "url": f"https://models.example/{MODEL_ID}/{path}",
                "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data),
                "format": (file_format or _FORMATS[Path(path).suffix]).value,
            }
        )
    )


def manifest_of(*files: ModelFile, model_id: str = MODEL_ID) -> ModelManifest:
    entry = ModelEntry(id=model_id, license="MIT", files=files)
    return ModelManifest(version=1, models=(entry,))


def write_model(root: Path, files: dict[str, bytes], *, model_id: str = MODEL_ID) -> Path:
    """Write `files` into the model's directory with private modes; return the directory."""
    directory = root / model_id
    directory.mkdir(mode=0o700, exist_ok=True)
    for name, data in files.items():
        target = directory / name
        # One level at a time: `parents=True` would give the levels above the last default modes.
        for parent in reversed(target.relative_to(directory).parents):
            (directory / parent).mkdir(mode=0o700, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o600)
    return directory


def store_for(root: Path, files: dict[str, bytes]) -> ModelStore:
    """A store whose manifest pins `files` exactly as given."""
    return ModelStore(root, manifest_of(*(pin(name, data) for name, data in files.items())))


def verified_stand_in(tmp_path: Path, files: dict[str, bytes], model_id: str) -> VerifiedModel:
    """A verified model named `model_id` holding `files`: the layout of a real one, tiny bytes."""
    root = tmp_path / "models"
    root.mkdir(mode=0o700, exist_ok=True)
    write_model(root, files, model_id=model_id)
    pins = (pin(name, data) for name, data in files.items())
    return ModelStore(root, manifest_of(*pins, model_id=model_id)).verify(model_id)


def downloaded_model(model_id: str) -> VerifiedModel | None:
    """The real, verified model under `$ORVANE_DATA`, or None when it was not downloaded."""
    data = os.environ.get("ORVANE_DATA")
    if data is None:
        return None
    store = ModelStore(Path(data) / MODELS_DIRNAME, load_manifest(SHIPPED_MANIFEST))
    try:
        return store.verify(model_id)
    except ModelSupplyError:
        return None
