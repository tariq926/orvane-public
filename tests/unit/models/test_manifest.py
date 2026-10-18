"""The model manifest: only HTTPS-sourced, hash-pinned, non-executable files are listable."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from orvane.models.errors import ManifestError, UnknownModelError
from orvane.models.manifest import (
    DEFAULT_MANIFEST_PATH,
    FileFormat,
    ModelManifest,
    load_manifest,
)
from orvane.voice.speech_to_text import WHISPER_TURBO_MODEL_ID
from orvane.voice.text_to_speech import (
    KOKORO_VOICE_MODEL_ID,
    PIPER_CONFIG_FILE,
    PIPER_VOICE_FILE,
    PIPER_VOICE_MODEL_ID,
)
from orvane_audio.vad import SILERO_FILE, SILERO_MODEL_ID

REPO_ROOT = Path(__file__).resolve().parents[3]
SHIPPED = REPO_ROOT / DEFAULT_MANIFEST_PATH
_SHA = "a" * 64
IMMUTABLE_URL = re.compile(
    r"https://(huggingface\.co/[^/]+/[^/]+/resolve"
    r"|raw\.githubusercontent\.com/[^/]+/[^/]+)/[0-9a-f]{40}/"
)
"""Sources the shipped manifest may use: a Hugging Face or GitHub file at a full commit id."""

_VALID: dict[str, Any] = {
    "version": 1,
    "models": [
        {
            "id": "voice-1",
            "license": "MIT",
            "files": [
                {
                    "path": "model.onnx",
                    "url": "https://models.example/rev/model.onnx",
                    "sha256": _SHA,
                    "size": 10,
                    "format": "onnx",
                },
                {
                    "path": "conf/tokens.txt",
                    "url": "https://models.example/rev/tokens.txt",
                    "sha256": _SHA,
                    "size": 10,
                    "format": "text",
                },
            ],
        }
    ],
}


def _with(path: str, value: object) -> dict[str, Any]:
    """`_VALID` with the dotted `path` set to `value` (or removed when `value` is `_DROP`)."""
    document = copy.deepcopy(_VALID)
    *parents, last = path.split(".")
    node: Any = document
    for part in parents:
        node = node[int(part)] if part.isdigit() else node[part]
    if value is _DROP:
        del node[last]
    else:
        node[last] = value
    return document


_DROP = object()
_FIRST = "models.0.files.0"


def _parse(document: object) -> ModelManifest:
    return ModelManifest.model_validate_json(json.dumps(document))


def test_a_valid_manifest_parses() -> None:
    manifest = _parse(_VALID)

    entry = manifest.entry("voice-1")
    assert entry.file("conf/tokens.txt").format is FileFormat.TEXT


@pytest.mark.parametrize(
    "document",
    [
        _with(f"{_FIRST}.url", "http://models.example/model.onnx"),
        _with(f"{_FIRST}.url", "file:///etc/model.onnx"),
        _with(f"{_FIRST}.url", "https:///model.onnx"),
        _with(f"{_FIRST}.url", "https://user:secret@models.example/model.onnx"),
        _with(f"{_FIRST}.url", "https://models.example/model.onnx#frag"),
        _with(f"{_FIRST}.path", "../escape.onnx"),
        _with(f"{_FIRST}.path", "/abs/model.onnx"),
        _with(f"{_FIRST}.path", ".hidden.onnx"),
        _with(f"{_FIRST}.path", "dir/../model.onnx"),
        _with(f"{_FIRST}.path", "dir\\model.onnx"),
        _with(f"{_FIRST}.path", "model.pt"),
        _with(f"{_FIRST}.path", "model.onnx.pkl"),
        _with(f"{_FIRST}.format", "pickle"),
        _with(f"{_FIRST}.format", "gguf"),
        _with(f"{_FIRST}.sha256", "A" * 64),
        _with(f"{_FIRST}.sha256", "a" * 63),
        _with(f"{_FIRST}.size", 0),
        _with(f"{_FIRST}.size", (64 << 30) + 1),
        _with("models.0.files.1.size", (16 << 20) + 1),
        _with(f"{_FIRST}.extra", "field"),
        _with(f"{_FIRST}.size", "10"),
        _with("models.0.files.1.path", "model.onnx"),
        _with("models.0.files", []),
        _with("models.0.license", _DROP),
        _with("models.0.license", "MIT License"),
        _with("models.0.id", "Voice_1"),
        _with("models.0.id", "../voice"),
        _with("version", 2),
        _with("version", True),
        {**_VALID, "models": [_VALID["models"][0], _VALID["models"][0]]},
    ],
)
def test_unsafe_or_malformed_pins_are_refused(document: object) -> None:
    with pytest.raises(ValidationError):
        _parse(document)


def test_an_unlisted_model_or_file_is_unknown() -> None:
    manifest = _parse(_VALID)

    with pytest.raises(UnknownModelError):
        manifest.entry("other")
    with pytest.raises(UnknownModelError):
        manifest.entry("voice-1").file("missing.onnx")


def test_load_reports_problems_by_location_without_values(tmp_path: Path) -> None:
    path = tmp_path / "manifest.yaml"
    path.write_text(json.dumps(_with(f"{_FIRST}.url", "http://leak.example/secret-token")))

    with pytest.raises(ManifestError) as caught:
        load_manifest(path)

    assert "models.0.files.0.url" in str(caught.value)
    assert "secret-token" not in str(caught.value)
    assert caught.value.__cause__ is None


def test_an_unreadable_manifest_is_a_manifest_error(tmp_path: Path) -> None:
    with pytest.raises(ManifestError):
        load_manifest(tmp_path / "absent.yaml")


# The manifest Orvane ships


def test_the_shipped_manifest_is_valid_and_pins_immutable_revisions() -> None:
    manifest = load_manifest(SHIPPED)

    assert manifest.models
    for model in manifest.models:
        for pinned in model.files:
            assert IMMUTABLE_URL.match(pinned.url), pinned.url


@pytest.mark.parametrize(
    "url",
    [
        "https://huggingface.co/owner/repo/resolve/main/model.onnx",
        "https://huggingface.co/owner/repo/resolve/v1.0/model.onnx",
        "https://raw.githubusercontent.com/owner/repo/master/model.onnx",
        "https://raw.githubusercontent.com/owner/repo/v6.2.3/model.onnx",
        "https://raw.githubusercontent.com/owner/repo/refs/heads/" + "a" * 40 + "/model.onnx",
        "https://github.com/owner/repo/raw/" + "a" * 40 + "/model.onnx",
        "https://example.com/owner/repo/resolve/" + "a" * 40 + "/model.onnx",
    ],
)
def test_the_pin_rule_refuses_mutable_or_unknown_sources(url: str) -> None:
    assert not IMMUTABLE_URL.match(url)


def test_the_shipped_manifest_has_the_voice_activity_model() -> None:
    entry = load_manifest(SHIPPED).entry(SILERO_MODEL_ID)

    assert entry.license == "MIT"
    assert [(pinned.path, pinned.format) for pinned in entry.files] == [
        (SILERO_FILE, FileFormat.ONNX)
    ]


def test_the_shipped_manifest_has_the_speech_to_text_model() -> None:
    entry = load_manifest(SHIPPED).entry("moonshine-base-en-int8")

    assert entry.license == "MIT"
    assert {pinned.path for pinned in entry.files} == {
        "preprocess.onnx",
        "encode.int8.onnx",
        "uncached_decode.int8.onnx",
        "cached_decode.int8.onnx",
        "tokens.txt",
    }


def test_the_shipped_manifest_has_the_text_to_speech_voice() -> None:
    entry = load_manifest(SHIPPED).entry(PIPER_VOICE_MODEL_ID)

    assert entry.license == "MIT"
    assert {pinned.path for pinned in entry.files} == {PIPER_VOICE_FILE, PIPER_CONFIG_FILE}


def test_a_model_is_downloaded_by_default_unless_marked_optional() -> None:
    assert not _parse(_VALID).entry("voice-1").optional
    assert _parse(_with("models.0.optional", True)).entry("voice-1").optional


def test_the_shipped_manifest_offers_the_accurate_recognizer_as_an_opt_in() -> None:
    manifest = load_manifest(SHIPPED)
    entry = manifest.entry(WHISPER_TURBO_MODEL_ID)

    assert entry.license == "MIT"
    assert entry.optional
    assert [(pinned.path, pinned.format) for pinned in entry.files] == [
        ("turbo-encoder.int8.onnx", FileFormat.ONNX),
        ("turbo-decoder.int8.onnx", FileFormat.ONNX),
        ("turbo-tokens.txt", FileFormat.TEXT),
    ]
    # A bare download still gives a full voice: only the upgrade and the old voice are optional.
    assert {model.id for model in manifest.models if model.optional} == {
        WHISPER_TURBO_MODEL_ID,
        PIPER_VOICE_MODEL_ID,
    }


def test_the_shipped_manifest_has_the_kokoro_voice_by_default() -> None:
    entry = load_manifest(SHIPPED).entry(KOKORO_VOICE_MODEL_ID)

    assert entry.license == "Apache-2.0"
    assert not entry.optional
    assert [(pinned.path, pinned.format) for pinned in entry.files] == [
        ("model.onnx", FileFormat.ONNX),
        ("voices.bin", FileFormat.DATA),
        ("tokens.txt", FileFormat.TEXT),
        ("lexicon-us-en.txt", FileFormat.TEXT),
        ("espeak-ng-data/phontab", FileFormat.DATA),
        ("espeak-ng-data/phonindex", FileFormat.DATA),
        ("espeak-ng-data/phondata", FileFormat.DATA),
        ("espeak-ng-data/intonations", FileFormat.DATA),
        ("espeak-ng-data/en_dict", FileFormat.DATA),
        ("espeak-ng-data/lang/gmw/en-US", FileFormat.DATA),
        ("espeak-ng-data/lang/gmw/en", FileFormat.DATA),
    ]


@pytest.mark.parametrize("path", ["voices.bin", "espeak-ng-data/phontab", "lang/gmw/en-US"])
def test_a_data_table_may_have_no_suffix_or_bin(path: str) -> None:
    document = _with(f"{_FIRST}.format", "data")
    document["models"][0]["files"][0]["path"] = path

    assert _parse(document).entry("voice-1").files[0].format is FileFormat.DATA


@pytest.mark.parametrize("path", ["weights.pkl", "model.pt", "checkpoint.ckpt", "voice.onnx"])
def test_a_data_table_cannot_wear_another_formats_name(path: str) -> None:
    document = _with(f"{_FIRST}.format", "data")
    document["models"][0]["files"][0]["path"] = path

    with pytest.raises(ValidationError):
        _parse(document)
