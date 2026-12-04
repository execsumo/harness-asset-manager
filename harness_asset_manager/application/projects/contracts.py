from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Iterable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal, Protocol

from harness_asset_manager.errors import MutationError

from .registry import FileIdentity

DIGEST_FRAME = b"HAM-ASSET\x00\x01"
SINGLE_FILE_NAME = "content"


@dataclass(frozen=True)
class RevisionFile:
    name: str
    content: bytes
    executable: bool


def revision_digest(files: Iterable[RevisionFile]) -> str:
    """Encode verified files as v1, with u64 big-endian counts and byte lengths.

    Snapshot readers still own portable-name, tree and file-type validation.
    """
    entries = sorted(((file.name.encode("utf-8"), file) for file in files), key=lambda entry: entry[0])
    digest = hashlib.sha256(DIGEST_FRAME)
    digest.update(len(entries).to_bytes(8, "big"))
    for name, file in entries:
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(b"\x01" if file.executable else b"\x00")
        digest.update(len(file.content).to_bytes(8, "big"))
        digest.update(file.content)
    return "sha256:" + digest.hexdigest()


@dataclass(frozen=True)
class ObjectExpectation:
    identity: FileIdentity
    digest: str


@dataclass(frozen=True)
class FileProbe:
    stamp: ObjectExpectation
    content: bytes


@dataclass(frozen=True)
class Publication:
    outcome: Literal["published", "collision", "conflict"]
    # Relative to the caller's retained staging directory, if still present.
    retained_name: str | None


class GuardedPublisher(Protocol):
    def publish(
        self,
        *,
        parent_fd: int,
        target_name: str,
        staging_fd: int,
        staged_name: str,
        staged: ObjectExpectation,
        expected: ObjectExpectation | None,
    ) -> Publication:
        """Publish a journaled staged object using single-component names.

        The fds must stay open on the verified filesystem. Expected None means
        exclusive create. An existing target requires exchange and verification
        of the displaced object. Keep the staged or displaced object on collision
        or conflict. Unsupported primitives fail before publication. The caller
        owns journal durability, descriptor reachability checks and recovery.
        """
        ...


def probe_file(root_fd: int, relative_path: PurePosixPath, *, max_bytes: int) -> FileProbe | None:
    """Read a regular, unlinked file through a verified root fd, or report absence."""
    parts = relative_path.parts
    if (
        relative_path.is_absolute() or not parts or max_bytes <= 0
        or any(part.casefold() in {"..", ".git"} or "\\" in part or "\x00" in part for part in parts)
    ):
        raise MutationError("Invalid checkout-relative file path.", 422)
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    file_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with ExitStack() as stack:
        parent_fd = root_fd
        device = os.fstat(root_fd).st_dev
        try:
            for component in parts[:-1]:
                parent_fd = os.open(component, directory_flags, dir_fd=parent_fd)
                stack.callback(os.close, parent_fd)
                if os.fstat(parent_fd).st_dev != device:
                    raise MutationError("Cross-filesystem checkout paths are unavailable.", 422)
                try:
                    os.stat(".git", dir_fd=parent_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise MutationError("Nested checkout paths are unavailable.", 422)

            name = parts[-1]
            initial = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
            if not stat.S_ISREG(initial.st_mode) or initial.st_nlink != 1 or initial.st_dev != device:
                raise MutationError("Expected a regular checkout file with a single link.", 422)
            try:
                fd = os.open(name, file_flags, dir_fd=parent_fd)
            except FileNotFoundError:
                raise MutationError("Checkout file disappeared during the read.", 409) from None
            with os.fdopen(fd, "rb") as handle:
                opened = os.fstat(handle.fileno())
                if _read_stamp(initial) != _read_stamp(opened):
                    raise MutationError("Checkout file changed during the read.", 409)
                if opened.st_size > max_bytes:
                    raise MutationError("Checkout file exceeds the read limit.", 422)
                content = handle.read(max_bytes + 1)
                try:
                    current = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
                except FileNotFoundError:
                    raise MutationError("Checkout file disappeared during the read.", 409) from None
                if (
                    _read_stamp(opened) != _read_stamp(os.fstat(handle.fileno()))
                    or _read_stamp(opened) != _read_stamp(current)
                    or len(content) != opened.st_size
                ):
                    raise MutationError("Checkout file changed during the read.", 409)
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise MutationError("Checkout path could not be safely read.", 422) from None
    digest = "sha256:" + hashlib.sha256(content).hexdigest()
    return FileProbe(ObjectExpectation(FileIdentity.from_stat(opened), digest), content)


def _read_stamp(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns
