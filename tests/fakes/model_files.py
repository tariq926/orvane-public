"""Small, real model files and their pins, for model supply-chain tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from orvane.models.manifest import FileFormat, ModelEntry, ModelFile, ModelManifest
from orvane.models.store import ModelStore

ONNX_BYTES = b"\x08\x08\x12\x04test" + bytes(range(64))
GGUF_BYTES = b"GGUF\x03\x00\x00\x00" + bytes(32)
SAFETENSORS_BYTES = len(b'{"a":1}').to_bytes(8, "little") + b'{"a":1}' + bytes(16)
TEXT_BYTES = b"<unk>\t0\n<s>\t1\n</s>\t2\n"
MODEL_ID = "tiny-test"

_FORMATS = {
    ".onnx": FileFormat.ONNX,
    ".gguf": FileFormat.GGUF,
    ".safetensors": FileFormat.SAFETENSORS,
    ".txt": FileFormat.TEXT,
    ".json": FileFormat.TEXT,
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
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o600)
    return directory


def store_for(root: Path, files: dict[str, bytes]) -> ModelStore:
    """A store whose manifest pins `files` exactly as given."""
    return ModelStore(root, manifest_of(*(pin(name, data) for name, data in files.items())))
