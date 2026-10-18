"""The local model store: model files are used only after they match their pins (ADR 0011).

Layout: `<root>/<model id>/<file path>`, normally under `$ORVANE_DATA/models`. Verification
checks, for every pinned file:

- it is a regular file reached without following symlinks, owned by the user and not writable
  by anyone else, in directories with the same properties;
- its size and SHA-256 equal the pin;
- its first bytes match the declared format, so a renamed pickle or archive is refused even if
  someone pinned its hash; a raw data table may hold any bytes except a pickle, an archive or a
  program.

A verified model's paths are handed to the runtime that loads it. Another process of the same
user could still swap a file afterwards; that user can already run arbitrary code, so the store
guards against corruption, tampering by others and mistakes, not against the user themself.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final, final

from orvane.models.errors import (
    ModelFormatError,
    ModelIntegrityError,
    ModelMissingError,
    ModelSupplyError,
    UnsafeModelStoreError,
)
from orvane.models.manifest import FileFormat, ModelEntry, ModelFile, ModelManifest

MODELS_DIRNAME: Final = "models"
READ_CHUNK_BYTES: Final = 1 << 20
_PRIVATE_DIR: Final = 0o700
_WRITABLE_BY_OTHERS: Final = stat.S_IWGRP | stat.S_IWOTH
_ONNX_FIRST_BYTE: Final = 0x08
"""ONNX files are `ModelProto` messages, which begin with field 1 (`ir_version`, a varint)."""
_GGUF_MAGIC: Final = b"GGUF"
_PICKLE_OPENINGS: Final = tuple(bytes([0x80, protocol]) for protocol in range(2, 6))
"""A pickle of protocol 2 to 5 opens with the PROTO opcode (0x80) and its protocol number."""
_CODE_OR_ARCHIVE_MAGIC: Final = (
    b"PK\x03\x04",  # zip, as PyTorch checkpoints are
    b"PK\x05\x06",  # empty zip
    b"\x1f\x8b",  # gzip
    b"BZh",  # bzip2
    b"\xfd7zXZ\x00",  # xz
    b"\x7fELF",  # executable
    b"#!",  # script
)
"""Openings a raw data table never has: content that is unpacked or run rather than read."""
_SAFETENSORS_HEADER_BYTES: Final = 8
_SAFETENSORS_MIN_JSON_BYTES: Final = len(b"{}")
_SNIFF_BYTES: Final = 16


@dataclass(frozen=True, slots=True)
class VerifiedModel:
    """A model whose every file matched its pin when it was checked."""

    entry: ModelEntry
    directory: Path

    def path(self, file: str) -> Path:
        """Return where pinned file `file` lives.

        Raises:
            UnknownModelError: The model has no such file.
        """
        return self.directory / self.entry.file(file).path


@final
class ModelStore:
    """Finds, prepares and verifies model directories under one root."""

    def __init__(self, root: Path, manifest: ModelManifest, *, uid: int | None = None) -> None:
        """Bind the store; nothing touches the filesystem until a method is called.

        Args:
            root: The directory holding one directory per model.
            manifest: The models that may be stored and loaded.
            uid: The user that must own everything; the current user by default.
        """
        self.root = root
        self.manifest = manifest
        self._uid = os.getuid() if uid is None else uid

    def directory(self, model_id: str) -> Path:
        """Return where model `model_id` is stored.

        Raises:
            UnknownModelError: The manifest does not list it.
        """
        return self.root / self.manifest.entry(model_id).id

    def prepare(self, model_id: str) -> Path:
        """Create the model's directory privately if needed and check it is safe to write to.

        Blocking file I/O.

        Raises:
            UnknownModelError: The manifest does not list it.
            UnsafeModelStoreError: The root or the model directory is not private to the user.
        """
        directory = self.directory(model_id)
        failed = True
        with suppress(OSError):
            self.root.mkdir(mode=_PRIVATE_DIR, parents=True, exist_ok=True)
            directory.mkdir(mode=_PRIVATE_DIR, exist_ok=True)
            failed = False
        if failed:
            raise UnsafeModelStoreError(f"model {model_id}: its directory cannot be created")
        self._check_directory(self.root, model_id)
        self._check_directory(directory, model_id)
        return directory

    def verify(self, model_id: str) -> VerifiedModel:
        """Check every file of `model_id` against its pin.

        Blocking: hashes every byte of the model. Async callers should use a worker thread.

        Raises:
            UnknownModelError: The manifest does not list it.
            ModelMissingError: A file has not been downloaded.
            UnsafeModelStoreError: A directory or file is not private, or is a symlink.
            ModelIntegrityError: A file's size or hash differs from its pin.
            ModelFormatError: A file's content does not match its declared format.
        """
        entry = self.manifest.entry(model_id)
        directory = self.root / entry.id
        self._check_directory(self.root, model_id)
        self._check_directory(directory, model_id)
        for pinned in entry.files:
            self.verify_file(entry, pinned)
        return VerifiedModel(entry, directory)

    def verify_file(self, entry: ModelEntry, pinned: ModelFile) -> None:
        """Check one file of `entry` against its pin; see `verify` for what can be raised."""
        directory = self.root / entry.id
        for parent in PurePosixPath(pinned.path).parents:
            if parent != PurePosixPath("."):
                self._check_directory(directory / parent, entry.id)
        _check_content(entry.id, pinned, self._read_pinned(directory, entry.id, pinned))

    def _read_pinned(self, directory: Path, model_id: str, pinned: ModelFile) -> _Content:
        fd, problem = _open_no_follow(directory / pinned.path)
        if fd is None:
            raise _open_failure(model_id, pinned.path, problem)
        try:
            info = os.fstat(fd)
            unsafe = self._unsafe(info, regular=True)
            if unsafe is None and info.st_size == pinned.size:
                return _read_content(fd, pinned)
        finally:
            os.close(fd)
        if unsafe is not None:
            raise UnsafeModelStoreError(f"model {model_id}: {pinned.path} {unsafe}")
        raise ModelIntegrityError(f"model {model_id}: {pinned.path} has the wrong size")

    def _check_directory(self, path: Path, model_id: str) -> None:
        info: os.stat_result | None = None
        with suppress(FileNotFoundError):
            info = path.lstat()
        if info is None:
            raise ModelMissingError(f"model {model_id} has not been downloaded")
        unsafe = self._unsafe(info, regular=False)
        if unsafe is not None:
            raise UnsafeModelStoreError(f"model {model_id}: a store directory {unsafe}")

    def _unsafe(self, info: os.stat_result, *, regular: bool) -> str | None:
        """Describe why a file or directory cannot be trusted, or return None if it can."""
        expected = stat.S_ISREG if regular else stat.S_ISDIR
        if not expected(info.st_mode):
            return "is not a regular file" if regular else "is not a real directory"
        if info.st_uid != self._uid:
            return "belongs to another user"
        if info.st_mode & _WRITABLE_BY_OTHERS:
            return "is writable by other users"
        return None


@dataclass(frozen=True, slots=True)
class _Content:
    """What verification needs from a file: its digest, length and opening bytes."""

    sha256: str
    length: int
    head: bytes
    text: bytes | None
    """The whole file, kept only for text files, which are small and checked as UTF-8."""


def _open_no_follow(path: Path) -> tuple[int | None, int | None]:
    """Open `path` read-only without following a final symlink; return (fd, errno)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as err:
        return None, err.errno
    return fd, None


def _open_failure(model_id: str, file: str, problem: int | None) -> ModelSupplyError:
    if problem == errno.ENOENT:
        return ModelMissingError(f"model {model_id}: {file} has not been downloaded")
    if problem == errno.ELOOP:
        return UnsafeModelStoreError(f"model {model_id}: {file} is a symlink")
    return ModelSupplyError(f"model {model_id}: {file} cannot be read")


def _read_content(fd: int, pinned: ModelFile) -> _Content:
    digest = hashlib.sha256()
    head = b""
    whole = bytearray() if pinned.format is FileFormat.TEXT else None
    length = 0
    while chunk := os.read(fd, READ_CHUNK_BYTES):
        digest.update(chunk)
        if len(head) < _SNIFF_BYTES:
            head += chunk[: _SNIFF_BYTES - len(head)]
        if whole is not None:
            whole += chunk
        length += len(chunk)
        if length > pinned.size:
            break
    return _Content(digest.hexdigest(), length, head, None if whole is None else bytes(whole))


def _check_content(model_id: str, pinned: ModelFile, content: _Content) -> None:
    if content.length != pinned.size or content.sha256 != pinned.sha256:
        raise ModelIntegrityError(f"model {model_id}: {pinned.path} does not match its pin")
    if not _looks_like(pinned.format, content, pinned.size):
        raise ModelFormatError(
            f"model {model_id}: {pinned.path} is not a {pinned.format.value} file"
        )


def _looks_like(file_format: FileFormat, content: _Content, size: int) -> bool:
    """Whether the content's opening bytes fit `file_format`; see the module docstring."""
    head = content.head
    match file_format:
        case FileFormat.ONNX:
            return head[:1] == bytes([_ONNX_FIRST_BYTE])
        case FileFormat.GGUF:
            return head.startswith(_GGUF_MAGIC)
        case FileFormat.SAFETENSORS:
            if len(head) <= _SAFETENSORS_HEADER_BYTES:
                return False
            header = int.from_bytes(head[:_SAFETENSORS_HEADER_BYTES], "little")
            within = _SAFETENSORS_MIN_JSON_BYTES <= header <= size - _SAFETENSORS_HEADER_BYTES
            return (
                within and head[_SAFETENSORS_HEADER_BYTES : _SAFETENSORS_HEADER_BYTES + 1] == b"{"
            )
        case FileFormat.TEXT:
            return content.text is not None and _is_plain_text(content.text)
        case FileFormat.DATA:
            return _is_raw_table(head)


def _is_raw_table(head: bytes) -> bool:
    """Whether `head` can open a raw table: anything but a pickle, an archive or a program.

    Only the PROTO opcode with a protocol number marks a pickle: espeak-ng's phoneme table also
    opens with 0x80, followed by 0x00.
    """
    return not head.startswith(_PICKLE_OPENINGS + _CODE_OR_ARCHIVE_MAGIC)


def _is_plain_text(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True
