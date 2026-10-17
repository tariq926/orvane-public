"""Downloads keep only files that match their pins, over HTTPS only, and leave nothing partial."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import httpx
import pytest
from fakes.model_files import MODEL_ID, ONNX_BYTES, TEXT_BYTES, store_for, write_model

from orvane.glassbox.egress_gate import DenialReason, EgressDeniedError
from orvane.models.download import download_client, fetch_model
from orvane.models.errors import (
    ModelDownloadError,
    ModelIntegrityError,
    UnknownModelError,
    UnsafeModelStoreError,
)
from orvane.models.manifest import ModelFile

_FILES = {"encoder.onnx": ONNX_BYTES, "vocab/tokens.txt": TEXT_BYTES}
_BASE = f"https://models.example/{MODEL_ID}/"

Handler = Callable[[httpx.Request], httpx.Response]


class _Server:
    """Serves the pinned bytes by URL, with per-test overrides, and counts requests."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.bodies = {_BASE + name: data for name, data in files.items()}
        self.requested: list[str] = []
        self.override: Handler | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requested.append(str(request.url))
        if self.override is not None:
            return self.override(request)
        body = self.bodies.get(str(request.url))
        if body is None:
            return httpx.Response(404)
        return httpx.Response(200, content=body)


def _public(_host: str) -> Sequence[str]:
    """Resolve every test host to a public address, so no test touches real DNS."""
    return ["93.184.215.14"]


@pytest.fixture
def server() -> _Server:
    return _Server(_FILES)


@pytest.fixture
def client(server: _Server) -> Iterator[httpx.Client]:
    with download_client(transport=httpx.MockTransport(server), resolver=_public) as opened:
        yield opened


def _leftovers(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.rglob(".partial-*"))


def test_missing_files_are_downloaded_privately_and_verified(
    root: Path, client: httpx.Client
) -> None:
    store = store_for(root, _FILES)
    announced: list[ModelFile] = []

    model = fetch_model(store, MODEL_ID, client, on_download=announced.append)

    assert model.path("encoder.onnx").read_bytes() == ONNX_BYTES
    assert model.path("vocab/tokens.txt").read_bytes() == TEXT_BYTES
    assert stat.S_IMODE(model.path("encoder.onnx").stat().st_mode) == 0o600
    assert stat.S_IMODE((model.directory / "vocab").stat().st_mode) == 0o700
    assert [pinned.path for pinned in announced] == ["encoder.onnx", "vocab/tokens.txt"]
    assert _leftovers(root) == []


def test_files_that_already_verify_are_not_fetched_again(
    root: Path, server: _Server, client: httpx.Client
) -> None:
    write_model(root, _FILES)
    store = store_for(root, _FILES)

    fetch_model(store, MODEL_ID, client)

    assert server.requested == []


def test_a_corrupted_file_is_replaced(root: Path, server: _Server, client: httpx.Client) -> None:
    write_model(root, {**_FILES, "encoder.onnx": ONNX_BYTES[:-1] + b"\xff"})
    store = store_for(root, _FILES)

    model = fetch_model(store, MODEL_ID, client)

    assert model.path("encoder.onnx").read_bytes() == ONNX_BYTES
    assert server.requested == [_BASE + "encoder.onnx"]


@pytest.mark.parametrize(
    "served",
    [ONNX_BYTES[:-1] + b"\xff", ONNX_BYTES[:-1], ONNX_BYTES + b"more"],
    ids=["altered", "short", "oversized"],
)
def test_a_download_that_does_not_match_its_pin_is_discarded(
    root: Path, server: _Server, client: httpx.Client, served: bytes
) -> None:
    store = store_for(root, _FILES)
    server.bodies[_BASE + "encoder.onnx"] = served

    with pytest.raises(ModelIntegrityError):
        fetch_model(store, MODEL_ID, client)

    assert not (root / MODEL_ID / "encoder.onnx").exists()
    assert _leftovers(root) == []


def test_an_existing_good_file_survives_a_bad_download_of_another(
    root: Path, server: _Server, client: httpx.Client
) -> None:
    write_model(root, {"encoder.onnx": ONNX_BYTES})
    store = store_for(root, _FILES)
    server.bodies[_BASE + "vocab/tokens.txt"] = b"tampered"

    with pytest.raises(ModelIntegrityError):
        fetch_model(store, MODEL_ID, client)

    assert (root / MODEL_ID / "encoder.onnx").read_bytes() == ONNX_BYTES


@pytest.mark.parametrize(
    "respond",
    [
        lambda _request: httpx.Response(404),
        lambda _request: httpx.Response(503),
        lambda _request: httpx.Response(302, headers={"Location": "http://models.example/x"}),
    ],
    ids=["not-found", "unavailable", "redirect-to-http"],
)
def test_failed_or_insecure_downloads_leave_nothing_behind(
    root: Path, server: _Server, client: httpx.Client, respond: Handler
) -> None:
    store = store_for(root, _FILES)
    server.override = respond

    with pytest.raises(ModelDownloadError) as caught:
        fetch_model(store, MODEL_ID, client)

    assert _leftovers(root) == []
    assert not (root / MODEL_ID / "encoder.onnx").exists()
    assert "models.example" not in str(caught.value)
    assert caught.value.__cause__ is None


def test_a_redirect_to_https_is_followed(root: Path, server: _Server, client: httpx.Client) -> None:
    store = store_for(root, _FILES)

    def via_cdn(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith(_BASE):
            cdn = url.replace("https://models.example/", "https://cdn.example/")
            return httpx.Response(302, headers={"Location": cdn})
        name = url.removeprefix(f"https://cdn.example/{MODEL_ID}/")
        return httpx.Response(200, content=_FILES[name])

    server.override = via_cdn

    model = fetch_model(store, MODEL_ID, client)

    assert model.path("encoder.onnx").read_bytes() == ONNX_BYTES


def test_a_network_failure_is_a_download_error(
    root: Path, server: _Server, client: httpx.Client
) -> None:
    store = store_for(root, _FILES)

    def unreachable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    server.override = unreachable

    with pytest.raises(ModelDownloadError):
        fetch_model(store, MODEL_ID, client)

    assert _leftovers(root) == []


def test_an_http_url_is_refused_before_any_request(root: Path) -> None:
    sent: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200)

    with (
        download_client(transport=httpx.MockTransport(record), resolver=_public) as client,
        pytest.raises(EgressDeniedError) as caught,
    ):
        client.get("http://models.example/x")

    assert caught.value.reason is DenialReason.SCHEME
    assert sent == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes files regardless of their mode")
def test_a_directory_it_cannot_write_is_reported_without_its_path(
    root: Path, client: httpx.Client
) -> None:
    directory = write_model(root, {})
    directory.chmod(0o500)
    store = store_for(root, _FILES)

    try:
        with pytest.raises(ModelDownloadError) as caught:
            fetch_model(store, MODEL_ID, client)
    finally:
        directory.chmod(0o700)

    assert str(root) not in str(caught.value)
    assert caught.value.__cause__ is None


def test_an_unsafe_store_is_refused_before_downloading(
    root: Path, server: _Server, client: httpx.Client
) -> None:
    root.chmod(0o777)
    store = store_for(root, _FILES)

    with pytest.raises(UnsafeModelStoreError):
        fetch_model(store, MODEL_ID, client)

    assert server.requested == []


def test_an_unlisted_model_is_never_downloaded(
    root: Path, server: _Server, client: httpx.Client
) -> None:
    store = store_for(root, _FILES)

    with pytest.raises(UnknownModelError):
        fetch_model(store, "other", client)

    assert server.requested == []
