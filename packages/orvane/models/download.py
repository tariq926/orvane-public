"""Download pinned model files over HTTPS and keep only the ones that match their pins (ADR 0011).

Each file is streamed into a private temporary file in the model's directory while it is hashed.
The download is abandoned as soon as it exceeds the pinned size; a finished download replaces the
target atomically only if its size and SHA-256 match. Nothing half-written or unverified is ever
left where the store would look for it.

Synchronous on purpose: this runs from the CLI, not on the daemon's event loop.
"""

from __future__ import annotations

import hashlib
import os
import secrets
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import BinaryIO, Final

import httpx

from orvane.common.log import get_logger
from orvane.glassbox import egress_gate
from orvane.glassbox.egress_gate import EgressDeniedError, Purpose, Resolver
from orvane.models.errors import (
    ModelDownloadError,
    ModelFormatError,
    ModelIntegrityError,
    ModelMissingError,
)
from orvane.models.manifest import ModelEntry, ModelFile
from orvane.models.store import ModelStore, VerifiedModel

DOWNLOAD_CHUNK_BYTES: Final = 1 << 20
CONNECT_TIMEOUT_S: Final = 15.0
READ_TIMEOUT_S: Final = 60.0
MAX_REDIRECTS: Final = 5
_PRIVATE_FILE: Final = 0o600
_PRIVATE_DIR: Final = 0o700
_PARTIAL_PREFIX: Final = ".partial-"

_log = get_logger(__name__)

Progress = Callable[[ModelFile], None]
"""Called before each file that has to be downloaded, for example to tell the user."""


def download_client(
    *, transport: httpx.BaseTransport | None = None, resolver: Resolver | None = None
) -> httpx.Client:
    """Return an HTTP client fit for model downloads, through the egress gate.

    Its route (`Purpose.MODEL_DOWNLOAD`) requires HTTPS to a public address for every request,
    each redirect hop included, and carries Public data only (ADR 0028).

    Args:
        transport: Replaces the network, in tests; it is gated all the same.
        resolver: Resolves host names, in tests; the system resolver by default.
    """
    return egress_gate.client(
        Purpose.MODEL_DOWNLOAD,
        transport=transport,
        resolver=resolver,
        follow_redirects=True,
        max_redirects=MAX_REDIRECTS,
        timeout=httpx.Timeout(READ_TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
    )


def fetch_model(
    store: ModelStore,
    model_id: str,
    client: httpx.Client,
    *,
    on_download: Progress | None = None,
) -> VerifiedModel:
    """Make sure every file of `model_id` is present and matches its pin.

    Files that already verify are kept. Missing files, and files whose bytes or format do not
    match, are downloaded again.

    Raises:
        UnknownModelError: The manifest does not list the model.
        UnsafeModelStoreError: The store is not private to the user, or holds a symlink.
        ModelDownloadError: A file could not be fetched.
        ModelIntegrityError: A downloaded file does not match its pin.
        ModelFormatError: A downloaded file matches its pin but not its declared format.
    """
    entry = store.manifest.entry(model_id)
    directory = store.prepare(model_id)
    for pinned in entry.files:
        stale: str | None = None
        try:
            store.verify_file(entry, pinned)
        except (ModelMissingError, ModelIntegrityError, ModelFormatError) as err:
            stale = type(err).__name__
        if stale is None:
            continue
        _log.info("model.download", model=entry.id, file=pinned.path, reason=stale)
        if on_download is not None:
            on_download(pinned)
        _download(client, entry, pinned, directory)
    return store.verify(model_id)


def _download(client: httpx.Client, entry: ModelEntry, pinned: ModelFile, directory: Path) -> None:
    target = directory / pinned.path
    partial = target.parent / f"{_PARTIAL_PREFIX}{secrets.token_hex(8)}"
    failure: str | None = None
    try:
        _make_private_parents(directory, target)
        _save_verified(client, entry, pinned, partial, target)
    except OSError as err:
        failure = type(err).__name__
    finally:
        with suppress(OSError):
            partial.unlink()
    if failure is not None:
        raise ModelDownloadError(f"model {entry.id}: {pinned.path} could not be saved ({failure})")


def _save_verified(
    client: httpx.Client, entry: ModelEntry, pinned: ModelFile, partial: Path, target: Path
) -> None:
    """Stream into `partial`, then move it over `target` only if it matches the pin."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    with os.fdopen(os.open(partial, flags, _PRIVATE_FILE), "wb") as sink:
        digest, length = _stream(client, entry, pinned, sink)
        sink.flush()
        os.fsync(sink.fileno())
    if length != pinned.size or digest != pinned.sha256:
        raise ModelIntegrityError(
            f"model {entry.id}: the downloaded {pinned.path} does not match its pin"
        )
    partial.replace(target)


def _stream(
    client: httpx.Client, entry: ModelEntry, pinned: ModelFile, sink: BinaryIO
) -> tuple[str, int]:
    """Copy the file's bytes into `sink`; return their SHA-256 and length."""
    digest = hashlib.sha256()
    length = 0
    failure: str | None = None
    try:
        with client.stream("GET", pinned.url) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes(DOWNLOAD_CHUNK_BYTES):
                length += len(chunk)
                if length > pinned.size:
                    break
                digest.update(chunk)
                sink.write(chunk)
    except (httpx.HTTPError, EgressDeniedError) as err:
        failure = type(err).__name__
    if failure is not None:
        raise ModelDownloadError(
            f"model {entry.id}: {pinned.path} could not be downloaded ({failure})"
        )
    return digest.hexdigest(), length


def _make_private_parents(directory: Path, target: Path) -> None:
    for parent in reversed(target.relative_to(directory).parents):
        if parent != Path():
            (directory / parent).mkdir(mode=_PRIVATE_DIR, exist_ok=True)
