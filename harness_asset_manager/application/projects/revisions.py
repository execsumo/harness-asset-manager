from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import unicodedata
from collections.abc import Iterable
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from .contracts import DIGEST_FRAME, RevisionFile, revision_digest

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


class RevisionStoreError(RuntimeError):
    """The local revision store could not be accessed safely."""


class RevisionIntegrityError(RevisionStoreError):
    """A stored object or supplied snapshot did not match its expected digest."""


def is_revision_digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def snapshot_digest(files: Iterable[RevisionFile]) -> str:
    """Hash verified snapshot bytes after checking names and tree topology."""
    return revision_digest(_snapshot_files(files))


def _snapshot_files(files: Iterable[RevisionFile]) -> tuple[RevisionFile, ...]:
    entries = tuple(files)
    if not entries:
        raise ValueError("A revision must contain at least one file.")
    paths: dict[tuple[str, ...], tuple[tuple[str, ...], bool]] = {}
    for file in entries:
        if not isinstance(file.name, str) or not isinstance(file.content, bytes) or type(file.executable) is not bool:
            raise ValueError("A revision file requires a name, bytes and a Boolean executable bit.")
        parts = tuple(file.name.split("/"))
        folded = tuple(unicodedata.normalize("NFC", part.casefold()) for part in parts)
        for part, portable in zip(parts, folded):
            if (
                portable in {"", ".", "..", ".git"}
                or part.endswith((" ", "."))
                or any(char in '\\:*?"<>|' or unicodedata.category(char) in {"Cc", "Cs"} for char in part)
            ):
                raise ValueError("Invalid revision file name.")
        for depth in range(1, len(parts) + 1):
            key = folded[:depth]
            path = parts[:depth]
            is_file = depth == len(parts)
            existing = paths.get(key)
            if existing is not None:
                if existing != (path, is_file):
                    raise ValueError("Revision names collide across files or directories.")
                if is_file:
                    raise ValueError("Duplicate revision file name.")
            paths[key] = path, is_file
    return tuple(sorted(entries, key=lambda entry: entry.name.encode("utf-8")))


REVISION_DIRECTORY = "project-revisions"


class RevisionStore:
    """Content-addressed source and rendered snapshots under the app data directory.

    Both use the same byte format and may share an object when their digests match.
    Callers keep the source and installed digests in separate fields and use the
    installed digest to recover a previously rendered snapshot.
    """

    def __init__(self, data_dir: Path) -> None:
        self.root = data_dir / REVISION_DIRECTORY

    def put(self, files: Iterable[RevisionFile], *, expected_digest: str | None = None) -> str:
        """Store or reuse a verified snapshot, optionally enforcing a known pin."""
        entries = _snapshot_files(files)
        digest = revision_digest(entries)
        if expected_digest is not None and digest != expected_digest:
            raise RevisionIntegrityError("Snapshot bytes do not match the expected digest.")
        name = _object_name(digest)
        try:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with self._directory() as directory:
                if _read_object(directory, name, digest) is None:
                    _publish(directory, name, digest, entries)
                os.fsync(directory)
        except OSError:
            raise RevisionStoreError("Could not store the local revision.") from None
        return digest

    def get(self, digest: str) -> tuple[RevisionFile, ...] | None:
        """Return verified bytes, or None if the digest has no local object."""
        name = _object_name(digest)
        try:
            with self._directory() as directory:
                return _read_object(directory, name, digest)
        except FileNotFoundError:
            return None
        except OSError:
            raise RevisionStoreError("Could not read the local revision.") from None

    @contextmanager
    def _directory(self) -> Iterator[int]:
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            yield fd
        finally:
            os.close(fd)


def _object_name(digest: str) -> str:
    if not is_revision_digest(digest):
        raise ValueError("Invalid revision digest.")
    return digest.removeprefix("sha256:")


def _read_object(directory: int, name: str, digest: str) -> tuple[RevisionFile, ...] | None:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise RevisionIntegrityError("A revision object must be a regular file.")
        frame = handle.read(info.st_size)
        if len(frame) != info.st_size or handle.read(1) or "sha256:" + hashlib.sha256(frame).hexdigest() != digest:
            raise RevisionIntegrityError("Stored revision bytes do not match their digest.")
    try:
        return _decode_frame(frame)
    except ValueError:
        raise RevisionIntegrityError("Stored revision has an invalid snapshot format.") from None


def _decode_frame(frame: bytes) -> tuple[RevisionFile, ...]:
    stream = io.BytesIO(frame)

    def take(size: int) -> bytes:
        if size > len(frame) - stream.tell():
            raise ValueError("Truncated revision frame.")
        return stream.read(size)

    if take(len(DIGEST_FRAME)) != DIGEST_FRAME:
        raise ValueError("Unsupported revision frame.")
    count = int.from_bytes(take(8), "big")
    files = []
    for _ in range(count):
        name = take(int.from_bytes(take(8), "big")).decode("utf-8")
        mode = take(1)
        if mode not in (b"\x00", b"\x01"):
            raise ValueError("Invalid revision executable bit.")
        content = take(int.from_bytes(take(8), "big"))
        files.append(RevisionFile(name, content, mode == b"\x01"))
    entries = _snapshot_files(files)
    if stream.tell() != len(frame) or tuple(files) != entries:
        raise ValueError("Noncanonical revision frame.")
    return entries


def _publish(directory: int, name: str, digest: str, entries: tuple[RevisionFile, ...]) -> None:
    temporary = ".stage-" + uuid4().hex
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(DIGEST_FRAME)
            handle.write(len(entries).to_bytes(8, "big"))
            for entry in entries:
                name_bytes = entry.name.encode("utf-8")
                handle.write(len(name_bytes).to_bytes(8, "big"))
                handle.write(name_bytes)
                handle.write(bytes((entry.executable,)))
                handle.write(len(entry.content).to_bytes(8, "big"))
                handle.write(entry.content)
            handle.flush()
            os.fchmod(handle.fileno(), 0o400)
            os.fsync(handle.fileno())
        try:
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        except FileExistsError:
            if _read_object(directory, name, digest) is None:
                raise RevisionStoreError("Concurrent revision publication disappeared.") from None
    finally:
        os.unlink(temporary, dir_fd=directory)
