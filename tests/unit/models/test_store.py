"""The model store: files are used only when private, unaltered and of their declared format."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import numpy as np
import pytest
from fakes.model_files import (
    GGUF_BYTES,
    MODEL_ID,
    ONNX_BYTES,
    SAFETENSORS_BYTES,
    TEXT_BYTES,
    manifest_of,
    pin,
    store_for,
    write_model,
)

from orvane.models.errors import (
    ModelFormatError,
    ModelIntegrityError,
    ModelMissingError,
    ModelSupplyError,
    UnknownModelError,
    UnsafeModelStoreError,
)
from orvane.models.manifest import FileFormat
from orvane.models.store import ModelStore

_FILES = {
    "encoder.onnx": ONNX_BYTES,
    "weights.gguf": GGUF_BYTES,
    "weights.safetensors": SAFETENSORS_BYTES,
    "vocab/tokens.txt": TEXT_BYTES,
}
_PICKLE = b"\x80\x04\x95" + bytes(32)
_ZIP = b"PK\x03\x04" + bytes(32)


def _store_with(root: Path, files: dict[str, bytes]) -> ModelStore:
    write_model(root, files)
    return store_for(root, files)


def test_a_model_that_matches_its_pins_is_verified(root: Path) -> None:
    store = _store_with(root, _FILES)

    model = store.verify(MODEL_ID)

    assert model.directory == root / MODEL_ID
    assert model.path("vocab/tokens.txt").read_bytes() == TEXT_BYTES
    with pytest.raises(UnknownModelError):
        model.path("other.onnx")


def test_an_unlisted_model_is_refused_before_touching_disk(root: Path) -> None:
    store = _store_with(root, _FILES)

    with pytest.raises(UnknownModelError):
        store.verify("not-listed")


def test_a_model_never_downloaded_is_missing(root: Path) -> None:
    store = store_for(root, _FILES)

    with pytest.raises(ModelMissingError):
        store.verify(MODEL_ID)


def test_a_store_root_that_does_not_exist_is_missing(tmp_path: Path) -> None:
    store = ModelStore(tmp_path / "absent", manifest_of(pin("a.onnx", ONNX_BYTES)))

    with pytest.raises(ModelMissingError):
        store.verify(MODEL_ID)


def test_a_missing_file_is_missing(root: Path) -> None:
    write_model(root, {"encoder.onnx": ONNX_BYTES})
    store = store_for(root, _FILES)

    with pytest.raises(ModelMissingError):
        store.verify(MODEL_ID)


@pytest.mark.parametrize(
    "stored",
    [
        ONNX_BYTES[:-1],
        ONNX_BYTES + b"\x00",
        ONNX_BYTES[:-1] + b"\xff",
    ],
    ids=["truncated", "extended", "altered"],
)
def test_a_file_that_differs_from_its_pin_is_refused(root: Path, stored: bytes) -> None:
    write_model(root, {"encoder.onnx": stored})
    store = store_for(root, {"encoder.onnx": ONNX_BYTES})

    with pytest.raises(ModelIntegrityError):
        store.verify(MODEL_ID)


@pytest.mark.parametrize(
    ("name", "data", "declared"),
    [
        ("model.onnx", _PICKLE, FileFormat.ONNX),
        ("model.onnx", _ZIP, FileFormat.ONNX),
        ("model.gguf", ONNX_BYTES, FileFormat.GGUF),
        ("model.safetensors", _PICKLE, FileFormat.SAFETENSORS),
        (
            "model.safetensors",
            (999).to_bytes(8, "little") + b"{}" + bytes(8),
            FileFormat.SAFETENSORS,
        ),
        ("model.safetensors", bytes(8), FileFormat.SAFETENSORS),
        ("tokens.txt", b"tok\x00en", FileFormat.TEXT),
        ("tokens.txt", b"\xff\xfe not utf-8", FileFormat.TEXT),
        ("voices.bin", _PICKLE, FileFormat.DATA),
        ("voices.bin", b"\x80\x02" + bytes(32), FileFormat.DATA),
        ("voices.bin", _ZIP, FileFormat.DATA),
        ("voices.bin", b"PK\x05\x06" + bytes(32), FileFormat.DATA),
        ("phontab", b"\x1f\x8b\x08" + bytes(32), FileFormat.DATA),
        ("phontab", b"BZh9" + bytes(32), FileFormat.DATA),
        ("phontab", b"\xfd7zXZ\x00" + bytes(32), FileFormat.DATA),
        ("phontab", b"\x7fELF" + bytes(32), FileFormat.DATA),
        ("phontab", b"#!/bin/sh\n" + bytes(32), FileFormat.DATA),
    ],
    ids=[
        "pickle-as-onnx",
        "zip-as-onnx",
        "onnx-as-gguf",
        "pickle-as-safetensors",
        "safetensors-header-too-long",
        "safetensors-headless",
        "text-with-nul",
        "text-not-utf8",
        "pickle-as-data",
        "pickle-protocol-2-as-data",
        "zip-as-data",
        "empty-zip-as-data",
        "gzip-as-data",
        "bzip2-as-data",
        "xz-as-data",
        "executable-as-data",
        "script-as-data",
    ],
)
def test_a_pinned_file_of_the_wrong_format_is_refused(
    root: Path, name: str, data: bytes, declared: FileFormat
) -> None:
    write_model(root, {name: data})
    store = ModelStore(root, manifest_of(pin(name, data, file_format=declared)))

    with pytest.raises(ModelFormatError):
        store.verify(MODEL_ID)


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("voices.bin", np.linspace(-1, 1, 64, dtype="<f4").tobytes()),
        # espeak-ng's phoneme table starts with 0x80 0x00: the pickle opcode byte, but not a pickle.
        ("phontab", b"\x80\x00\x00\x00#\x00\x00\x00" + bytes(32)),
        ("espeak/lang/en-US", b"name English (America)\nlanguage en-us 2\n"),
    ],
    ids=["voice-table", "phoneme-table", "language-file"],
)
def test_raw_data_tables_are_accepted(root: Path, name: str, data: bytes) -> None:
    write_model(root, {name: data})
    store = ModelStore(root, manifest_of(pin(name, data, file_format=FileFormat.DATA)))

    assert store.verify(MODEL_ID).path(name).read_bytes() == data


# Who can reach the files


@pytest.fixture
def victim(tmp_path: Path) -> Path:
    """A file outside the store that a symlink could point at."""
    path = tmp_path / "elsewhere.onnx"
    path.write_bytes(ONNX_BYTES)
    path.chmod(0o600)
    return path


def test_a_symlinked_file_is_refused_even_if_its_target_matches(root: Path, victim: Path) -> None:
    directory = write_model(root, {})
    (directory / "encoder.onnx").symlink_to(victim)
    store = store_for(root, {"encoder.onnx": ONNX_BYTES})

    with pytest.raises(UnsafeModelStoreError):
        store.verify(MODEL_ID)


def test_a_symlinked_model_directory_is_refused(root: Path, tmp_path: Path) -> None:
    real = write_model(tmp_path, {"encoder.onnx": ONNX_BYTES}, model_id="real")
    (root / MODEL_ID).symlink_to(real)
    store = store_for(root, {"encoder.onnx": ONNX_BYTES})

    with pytest.raises(UnsafeModelStoreError):
        store.verify(MODEL_ID)


def test_a_symlinked_subdirectory_is_refused(root: Path, tmp_path: Path) -> None:
    elsewhere = write_model(tmp_path, {"tokens.txt": TEXT_BYTES}, model_id="vocab-elsewhere")
    directory = write_model(root, {})
    (directory / "vocab").symlink_to(elsewhere)
    store = store_for(root, {"vocab/tokens.txt": TEXT_BYTES})

    with pytest.raises(UnsafeModelStoreError):
        store.verify(MODEL_ID)


@pytest.mark.parametrize("target", ["file", "model_dir", "root"])
def test_anything_writable_by_others_is_refused(root: Path, target: str) -> None:
    directory = write_model(root, {"encoder.onnx": ONNX_BYTES})
    store = store_for(root, {"encoder.onnx": ONNX_BYTES})
    path = {"file": directory / "encoder.onnx", "model_dir": directory, "root": root}[target]
    path.chmod(stat.S_IMODE(path.stat().st_mode) | stat.S_IWGRP)

    with pytest.raises(UnsafeModelStoreError):
        store.verify(MODEL_ID)


def test_files_owned_by_another_user_are_refused(root: Path) -> None:
    write_model(root, {"encoder.onnx": ONNX_BYTES})
    store = ModelStore(root, manifest_of(pin("encoder.onnx", ONNX_BYTES)), uid=os.getuid() + 1)

    with pytest.raises(UnsafeModelStoreError):
        store.verify(MODEL_ID)


def test_a_fifo_in_place_of_a_file_is_refused_without_blocking(root: Path) -> None:
    directory = write_model(root, {})
    os.mkfifo(directory / "encoder.onnx", 0o600)
    store = store_for(root, {"encoder.onnx": ONNX_BYTES})

    with pytest.raises(UnsafeModelStoreError):
        store.verify(MODEL_ID)


def test_a_regular_file_in_place_of_the_model_directory_is_refused(root: Path) -> None:
    (root / MODEL_ID).write_bytes(b"")
    store = store_for(root, {"encoder.onnx": ONNX_BYTES})

    with pytest.raises(UnsafeModelStoreError):
        store.verify(MODEL_ID)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads files regardless of their mode")
def test_an_unreadable_file_is_reported_without_its_path(root: Path) -> None:
    directory = write_model(root, {"encoder.onnx": ONNX_BYTES})
    (directory / "encoder.onnx").chmod(0)
    store = store_for(root, {"encoder.onnx": ONNX_BYTES})

    with pytest.raises(ModelSupplyError) as caught:
        store.verify(MODEL_ID)

    assert str(root) not in str(caught.value)
    assert caught.value.__cause__ is None


def test_refusals_never_quote_the_store_location(root: Path) -> None:
    write_model(root, {"encoder.onnx": _PICKLE})
    store = ModelStore(root, manifest_of(pin("encoder.onnx", _PICKLE, file_format=FileFormat.ONNX)))

    with pytest.raises(ModelFormatError) as caught:
        store.verify(MODEL_ID)

    assert str(root) not in str(caught.value)
    assert "encoder.onnx" in str(caught.value)


# Preparing the store


def test_prepare_creates_private_directories(tmp_path: Path) -> None:
    root = tmp_path / "data" / "models"
    store = ModelStore(root, manifest_of(pin("a.onnx", ONNX_BYTES)))

    directory = store.prepare(MODEL_ID)

    assert directory == root / MODEL_ID
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700


def test_prepare_refuses_an_existing_root_others_can_write(root: Path) -> None:
    root.chmod(0o777)
    store = ModelStore(root, manifest_of(pin("a.onnx", ONNX_BYTES)))

    with pytest.raises(UnsafeModelStoreError):
        store.prepare(MODEL_ID)


def test_prepare_reports_a_directory_it_cannot_create(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_bytes(b"")
    store = ModelStore(blocker / "models", manifest_of(pin("a.onnx", ONNX_BYTES)))

    with pytest.raises(UnsafeModelStoreError) as caught:
        store.prepare(MODEL_ID)

    assert caught.value.__cause__ is None
