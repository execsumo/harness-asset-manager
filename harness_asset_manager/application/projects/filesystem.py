"""Guarded, local publication. No application routes compose this module yet.

The caller supplies an independently verified root and a dedicated, private,
same-device recovery directory. Use one machine-local recovery directory per
root, acquire any existing family-store locks, and validate Git index
boundaries and portability before calling apply or recover. Preference
publication uses a final source check and maps a missing settings parent to a
directory create. No parent is created as a side effect.

The journal records intent before any target rename. Recovery only rolls
forward a known prefix. It never rolls back or removes a displaced object,
including one that an outside editor still has open. Completed work retains
its backups. A caller-managed retention policy is deliberately absent.

Reachability checks detect observable races. They do not lock out external
writers or pin the pathname to a descriptor. A detached directory may need
manual location, and an editor can write after the last check. Digests cover
bytes and package executability, and the journal checks object identities and
modes. It does not fingerprint ACLs or extended attributes.
"""
from __future__ import annotations

import ctypes
import errno
import fcntl
import hashlib
import os
import re
import stat
import sys
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Literal
from uuid import UUID, uuid4

from pydantic import TypeAdapter

from harness_asset_manager.errors import MutationError

from .contracts import (
    ObjectExpectation,
    Publication,
    RevisionFile,
    probe_file,
    revision_digest,
)
from .recovery import known_project_edit_target
from .registry import FileIdentity

_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_MAX_BYTES = 16 * 1024 * 1024
_MAX_ENTRIES = 1024
_MAX_TARGET_DIRECTORY_ENTRIES = 4096
_MAX_DEPTH = 16
_MAX_STEPS = 16
_JOURNAL_LIMIT = 128 * 1024
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_INTENT_NAME = re.compile(r"intent-[0-9a-f]{64}")
PublicationPurpose = Literal["asset_transfer", "copy_preferences", "project_asset_edit", "user_import"]


@dataclass(frozen=True)
class Write:
    path: PurePosixPath
    parent: FileIdentity
    expected: ObjectExpectation | None
    content: bytes | tuple[RevisionFile, ...]
    mode: int | None = None

    # Single-file expectations use the raw byte hash. Directory expectations
    # use the revision digest. When replacing a file, pass its preview mode to
    # detect a mode-only race before staging.
    expected_mode: int | None = None


@dataclass(frozen=True)
class _Object:
    stamp: ObjectExpectation
    mode: int


@dataclass(frozen=True)
class _Step:
    path: str
    parent: FileIdentity
    before: _Object | None
    candidate: _Object


@dataclass(frozen=True)
class _Intent:
    version: int
    purpose: PublicationPurpose
    guarded: bool
    root: FileIdentity
    marker: FileIdentity | None
    storage: FileIdentity
    transaction: FileIdentity
    steps: tuple[_Step, ...]
    logical_paths: tuple[str, ...]


@dataclass(frozen=True)
class PublicationReview:
    purpose: PublicationPurpose
    paths: tuple[PurePosixPath, ...]
    state: Literal["published", "partial", "changed", "complete"]


_INTENT = TypeAdapter(_Intent)


def _recovery() -> MutationError:
    return MutationError("Publication requires recovery. Retained objects must be preserved.", 409, code="recovery_required")


def _stale() -> MutationError:
    return MutationError("The publication target changed after preview.", 409, code="stale_preview")


def _unsupported() -> MutationError:
    return MutationError("Guarded publication is unavailable on this filesystem.", 422)


def _identity(fd: int) -> FileIdentity:
    return FileIdentity.from_stat(os.fstat(fd))


def _walk(
    fd: int, parts: tuple[str, ...], stack: ExitStack, *, checkout: bool, canonical: bool = False,
    user_store: tuple[tuple[str, ...], FileIdentity] | None = None,
) -> int:
    device = os.fstat(fd).st_dev
    chain: list[tuple[int, str, int]] = []
    for part in parts:
        child = os.open(part, _DIRECTORY, dir_fd=fd)
        stack.callback(os.close, child)
        chain.append((fd, part, child))
        fd = child
    for depth in range(len(chain), 0, -1):
        parent, part, child = chain[depth - 1]
        if canonical:
            _check_spelling(parent, part)
        info = _entry(parent, part)
        identity = _identity(child)
        if info is None or FileIdentity.from_stat(info) != identity:
            raise _recovery()
        nested_checkout = checkout and _marker(child) is not None and user_store != (parts[:depth], identity)
        if checkout and (identity.device != device or nested_checkout):
            raise MutationError("Publication cannot cross filesystems or nested checkouts.", 422)
    return fd


@contextmanager
def _open_absolute(path: Path) -> Iterator[int]:
    """Check every named edge of the no-follow absolute walk before lending it."""
    with ExitStack() as stack:
        fd = os.open(path.anchor, _DIRECTORY)
        stack.callback(os.close, fd)
        yield _walk(fd, path.parts[1:], stack, checkout=False)


def _entry(fd: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _marker(fd: int) -> FileIdentity | None:
    entry = _entry(fd, ".git")
    return FileIdentity.from_stat(entry) if entry is not None else None


def _name(name: str) -> bool:
    return (
        name not in {"", ".", ".."} and name.casefold() != ".git"
        and not any(character in name for character in "/\\\0")
        and len(name.encode("utf-8")) <= 255
    )


def _path_parts(path: PurePosixPath) -> tuple[str, ...]:
    parts = path.parts
    if path.is_absolute() or not 0 < len(parts) <= _MAX_DEPTH or not all(map(_name, parts)):
        raise ValueError("Expected a bounded, relative publication path.")
    return parts


def _portable(parts: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(unicodedata.normalize("NFD", part).casefold() for part in parts)


def _check_spelling(fd: int, name: str) -> None:
    key = _portable((name,))
    with os.scandir(fd) as entries:
        for count, entry in enumerate(entries, start=1):
            if count > _MAX_TARGET_DIRECTORY_ENTRIES or (entry.name != name and _portable((entry.name,)) == key):
                raise _recovery()


def _check_paths(paths: tuple[PurePosixPath, ...]) -> None:
    spellings: dict[tuple[str, ...], tuple[str, ...]] = {}
    keys = []
    for path in paths:
        parts = _path_parts(path)
        key = _portable(parts)
        keys.append(key)
        for end in range(1, len(parts)):
            if spellings.setdefault(key[:end], parts[:end]) != parts[:end]:
                raise ValueError("Publication paths have ambiguous component spelling.")
    keys.sort()
    if not keys or any(right[:len(left)] == left for left, right in zip(keys, keys[1:])):
        raise ValueError("Publication paths must be distinct and cannot contain one another.")


@contextmanager
def _parent(
    root_fd: int, path: PurePosixPath, *, canonical: bool = False,
    user_store: tuple[tuple[str, ...], FileIdentity] | None = None,
) -> Iterator[int]:
    with ExitStack() as stack:
        yield _walk(root_fd, _path_parts(path)[:-1], stack, checkout=True, canonical=canonical, user_store=user_store)


def _read_stamp(entry: os.stat_result) -> tuple[int, ...]:
    return entry.st_dev, entry.st_ino, entry.st_mode, entry.st_nlink, entry.st_size, entry.st_mtime_ns, entry.st_ctime_ns


def _snapshot(fd: int, name: str, *, only_member: str | None = None) -> _Object | None:
    # Hold directory descriptors and recheck every entry after the bounded walk.
    # This detects observed changes, even for in-place writes that leave parent
    # timestamps alone. External processes can still edit after the last read.
    initial = _entry(fd, name)
    if initial is None:
        return None
    files: list[RevisionFile] = []
    checked: list[tuple[int, str, tuple[int, ...]]] = []
    remaining = _MAX_BYTES

    def read(parent: int, leaf: str, relative: tuple[str, ...], stack: ExitStack) -> str | None:
        nonlocal remaining
        info = _entry(parent, leaf)
        if (
            info is None or info.st_dev != initial.st_dev or len(relative) > _MAX_DEPTH
            or len(checked) >= _MAX_ENTRIES
        ):
            raise _recovery()
        stamp = _read_stamp(info)
        checked.append((parent, leaf, stamp))
        if stat.S_ISREG(info.st_mode):
            probe = probe_file(parent, PurePosixPath(leaf), max_bytes=max(remaining, 1))
            if probe is None or probe.stamp.identity != FileIdentity.from_stat(info) or len(probe.content) > remaining:
                raise _recovery()
            remaining -= len(probe.content)
            if relative:
                # Package modes are canonical. An outside chmod must not be
                # collapsed into the same executable-bit digest.
                mode = stat.S_IMODE(info.st_mode)
                if mode not in {0o644, 0o755}:
                    raise _recovery()
                files.append(RevisionFile("/".join(relative), probe.content, mode == 0o755))
            return probe.stamp.digest
        if not stat.S_ISDIR(info.st_mode):
            raise _recovery()
        child = os.open(leaf, _DIRECTORY, dir_fd=parent)
        stack.callback(os.close, child)
        if _read_stamp(os.fstat(child)) != stamp or (relative and stat.S_IMODE(info.st_mode) != 0o755):
            raise _recovery()
        keys: set[str] = set()
        with os.scandir(child) as entries:
            for entry in entries:
                part = entry.name
                if not _name(part):
                    raise _recovery()
                key = _portable((part,))[0]
                if key in keys:
                    raise _recovery()
                keys.add(key)
                read(child, part, (*relative, part), stack)
        if not keys:
            raise _recovery()
        return None

    if initial.st_dev != os.fstat(fd).st_dev:
        raise _recovery()
    with ExitStack() as stack:
        digest = read(fd, name, (), stack)
        for parent, leaf, stamp in checked:
            info = _entry(parent, leaf)
            if info is None or _read_stamp(info) != stamp:
                raise _recovery()
        current = _entry(fd, name)
        if current is None or _read_stamp(initial) != _read_stamp(current):
            raise _recovery()
    if only_member is not None and [file.name for file in files] != [only_member]:
        raise _recovery()
    return _Object(ObjectExpectation(FileIdentity.from_stat(initial), digest or revision_digest(files)), initial.st_mode)


class _NativeRename:
    def __init__(self) -> None:
        libc = ctypes.CDLL(None, use_errno=True)
        if sys.platform == "darwin":
            rename = getattr(libc, "renameatx_np", None)
            self._exclusive = 4
        elif sys.platform == "linux":
            rename = getattr(libc, "renameat2", None)
            self._exclusive = 1
        else:
            rename = None
        if rename is None:
            raise _unsupported()
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        rename.restype = ctypes.c_int
        self._rename = rename

    def __call__(self, src: int, source: str, dst: int, target: str, *, exchange: bool) -> None:
        if self._rename(src, os.fsencode(source), dst, os.fsencode(target), 2 if exchange else self._exclusive):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))


def _write(fd: int, name: str, content: bytes, mode: int = 0o600) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, mode, dir_fd=fd), "wb") as handle:
        os.fchmod(handle.fileno(), mode)
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


@contextmanager
def _directory(fd: int, name: str, *, create: bool = False, mode: int = 0o700) -> Iterator[int]:
    if create:
        os.mkdir(name, 0o700, dir_fd=fd)
    child = os.open(name, _DIRECTORY, dir_fd=fd)
    try:
        if create:
            os.fchmod(child, mode)
        yield child
    finally:
        os.close(child)


def _preflight(rename: _NativeRename, storage_fd: int, parents: tuple[int, ...]) -> None:
    """Exercise both flags across directories, on the same device as the targets.

    Probe entries live in the private transaction and are retained. In particular
    error handling never recursively removes a name whose identity may have changed.
    """
    try:
        os.fsync(storage_fd)
        for parent in parents:
            if _identity(parent).device != _identity(storage_fd).device:
                raise _unsupported()
            os.fsync(parent)
        with (
            _directory(storage_fd, f"probe-{uuid4().hex}", create=True) as scratch,
            _directory(scratch, "source", create=True) as source,
            _directory(scratch, "destination", create=True) as target,
        ):
            _write(source, "file", b"source")
            _write(target, "file", b"target")
            os.mkdir("dir", 0o700, dir_fd=source)
            os.mkdir("dir", 0o700, dir_fd=target)
            for name in ("file", "dir"):
                before = os.stat(name, dir_fd=source, follow_symlinks=False)
                displaced = os.stat(name, dir_fd=target, follow_symlinks=False)
                try:
                    rename(source, name, target, name, exchange=False)
                except OSError as error:
                    if error.errno != errno.EEXIST:
                        raise
                else:
                    raise _unsupported()
                rename(source, name, target, name, exchange=True)
                if (
                    FileIdentity.from_stat(os.stat(name, dir_fd=source, follow_symlinks=False))
                    != FileIdentity.from_stat(displaced)
                    or FileIdentity.from_stat(os.stat(name, dir_fd=target, follow_symlinks=False))
                    != FileIdentity.from_stat(before)
                ):
                    raise _unsupported()
                rename(source, name, target, f"new-{name}", exchange=False)
                if _entry(source, name) is not None or FileIdentity.from_stat(
                    os.stat(f"new-{name}", dir_fd=target, follow_symlinks=False)
                ) != FileIdentity.from_stat(displaced):
                    raise _unsupported()
            os.fsync(source)
            os.fsync(target)
    except OSError:
        raise _unsupported() from None


class _NativePublisher:
    """GuardedPublisher for prepared, probed transaction descriptors only."""

    def __init__(self, rename: _NativeRename) -> None:
        self._rename = rename

    def publish(
        self, *, parent_fd: int, target_name: str, staging_fd: int, staged_name: str,
        staged: ObjectExpectation, expected: ObjectExpectation | None,
    ) -> Publication:
        if not _name(target_name) or not _name(staged_name):
            raise ValueError("Expected single-component publication names.")
        candidate = _snapshot(staging_fd, staged_name)
        if candidate is None or candidate.stamp != staged:
            return Publication("conflict", staged_name)
        if expected is not None:
            try:
                target = _snapshot(parent_fd, target_name)
            except MutationError:
                return Publication("conflict", staged_name)
            if target is None or target.stamp != expected:
                return Publication("conflict", staged_name)
        try:
            self._rename(staging_fd, staged_name, parent_fd, target_name, exchange=expected is not None)
        except OSError as error:
            if expected is None and error.errno == errno.EEXIST:
                return Publication("collision", staged_name)
            if expected is not None and error.errno == errno.ENOENT:
                return Publication("conflict", staged_name)
            raise
        retained = staged_name if expected is not None else None
        if expected is not None:
            try:
                displaced = _snapshot(staging_fd, staged_name)
            except (OSError, MutationError, ValueError):
                return Publication("conflict", retained)
            if displaced is None or displaced.stamp != expected:
                return Publication("conflict", retained)
        return Publication("published", retained)


def _stage(fd: int, name: str, write: Write) -> _Object:
    mode = write.mode
    if isinstance(write.content, bytes):
        mode = mode if mode is not None else 0o600
        if len(write.content) > _MAX_BYTES:
            raise ValueError("Staged file exceeds the size limit.")
        _write(fd, name, write.content, mode)
        digest = "sha256:" + hashlib.sha256(write.content).hexdigest()
    else:
        mode = mode if mode is not None else 0o755
        files = write.content
        if len(files) >= _MAX_ENTRIES or sum(len(file.content) for file in files) > _MAX_BYTES:
            raise ValueError("Staged package exceeds the size limit.")
        paths = tuple(PurePosixPath(file.name) for file in files)
        _check_paths(paths)
        with _directory(fd, name, create=True, mode=mode) as package, ExitStack() as stack:
            opened: dict[tuple[str, ...], int] = {(): package}
            for file, path in zip(files, paths, strict=True):
                if path.as_posix() != file.name:
                    raise ValueError("Package members require canonical relative names.")
                parts = path.parts
                for end in range(1, len(parts)):
                    prefix = parts[:end]
                    if prefix not in opened:
                        opened[prefix] = stack.enter_context(
                            _directory(opened[prefix[:-1]], prefix[-1], create=True, mode=0o755)
                        )
                _write(opened[parts[:-1]], parts[-1], file.content, 0o755 if file.executable else 0o644)
            for child in reversed(opened.values()):
                os.fsync(child)
        digest = revision_digest(files)
    candidate = _snapshot(fd, name)
    if candidate is None or candidate.stamp.digest != digest or stat.S_IMODE(candidate.mode) != mode:
        raise _recovery()
    return candidate


class JournaledPublisher:
    """Ordered apply, read-only pending listing, and explicit restart recovery.

    Order writes with the payload first and the lockfile/receipt last. An
    absent parent can itself be the create target. Only regular single-link
    files and bounded packages of canonical-mode files/directories can be
    verified. The caller supplies established scope/parent identities and
    authorized paths; this module does not validate registration or previews.
    """

    def __init__(
        self, root: Path, root_identity: FileIdentity, storage: Path, storage_identity: FileIdentity, *,
        user_store: tuple[Path, FileIdentity] | None = None, project: bool = False,
    ) -> None:
        root_key = _portable(root.parts)
        storage_key = _portable(storage.parts)
        if (
            not root.is_absolute() or not storage.is_absolute()
            or ".." in root.parts or ".." in storage.parts
            or root_key[:len(storage_key)] == storage_key
            or root_identity == storage_identity
            or root_identity.device != storage_identity.device
        ):
            raise _unsupported()
        self._root = root
        self._root_identity = root_identity
        self._storage = storage
        self._storage_identity = storage_identity
        self._project = project
        self._reserved = storage_key[len(root_key):] if storage_key[:len(root_key)] == root_key else ()
        self._user_store = (user_store[0].relative_to(root).parts, user_store[1]) if user_store else None

    def _check_targets(self, paths: tuple[PurePosixPath, ...]) -> None:
        _check_paths(paths)
        for path in paths:
            key = _portable(path.parts)
            overlap = min(len(key), len(self._reserved))
            if overlap and key[:overlap] == self._reserved[:overlap]:
                raise ValueError("A publication target overlaps the recovery directory.")

    def pending(self) -> tuple[UUID, ...]:
        """Inspect the journal without replaying it or creating any files."""
        with self._open_storage() as storage:
            return self._pending(storage)

    def review_published(
        self, transaction_id: UUID, *,
        known_targets: Callable[[PublicationPurpose, tuple[PurePosixPath, ...], tuple[PurePosixPath, ...]], bool],
        confirm: bool = False,
    ) -> PublicationReview:
        """Verify a guarded journal and optionally finalize an already published write."""
        try:
            with (
                self._open_storage(exclusive=confirm) as storage, self._open_root() as root,
                _directory(storage, transaction_id.hex) as tx, ExitStack() as stack,
            ):
                intent = self._load(tx)
                paths = tuple(PurePosixPath(step.path) for step in intent.steps)
                logical = tuple(PurePosixPath(path) for path in intent.logical_paths)
                if not intent.guarded or not known_targets(intent.purpose, paths, logical):
                    raise _recovery()
                reported = logical or paths
                complete = self._complete(tx)
                if complete and not confirm:
                    return PublicationReview(intent.purpose, reported, "complete")
                try:
                    parents = tuple(stack.enter_context(_parent(root, path, user_store=self._user_store)) for path in paths)
                    self._reachable(storage, root, tx, transaction_id, intent, parents)
                    count = self._prefix(tx, intent, parents)
                except (OSError, ValueError, MutationError):
                    return PublicationReview(intent.purpose, reported, "changed")
                if count != len(paths):
                    return PublicationReview(intent.purpose, reported, "partial")
                if complete:
                    return PublicationReview(intent.purpose, reported, "complete")
                if confirm:
                    for parent in parents:
                        os.fsync(parent)
                    os.fsync(tx)
                    os.fsync(storage)
                    if self._prefix(tx, intent, parents) != len(paths):
                        raise _recovery()
                    self._reachable(storage, root, tx, transaction_id, intent, parents)
                    _write(tx, "complete", b"")
                    os.fsync(tx)
                return PublicationReview(intent.purpose, reported, "published")
        except (OSError, ValueError, MutationError):
            raise _recovery() from None

    def apply(
        self, writes: tuple[Write, ...], *,
        before_publish: Callable[[PurePosixPath], None] | None = None,
        purpose: PublicationPurpose = "asset_transfer",
        logical_paths: tuple[PurePosixPath, ...] = (),
    ) -> UUID:
        rename = _NativeRename()
        if not 0 < len(writes) <= _MAX_STEPS:
            raise ValueError("Invalid number of publication targets.")
        if purpose == "copy_preferences" and (len(writes) != 1 or before_publish is None):
            raise ValueError("Preference publication requires one guarded target.")
        if purpose == "user_import" and (
            len(writes) != 2 or before_publish is None or any(write.expected is not None for write in writes)
        ):
            raise ValueError("User import requires two guarded exclusive creates.")
        self._check_logical_paths(purpose, logical_paths, tuple(write.path for write in writes))
        if purpose == "project_asset_edit":
            write = writes[0]
            primary = logical_paths[0]
            if before_publish is None:
                raise ValueError("Project asset edits require a publication guard.")
            if write.path == primary:
                if not isinstance(write.content, bytes):
                    raise ValueError("A project asset's primary target must be a file.")
            elif (
                write.expected is not None or isinstance(write.content, bytes)
                or tuple(file.name for file in write.content) != (primary.relative_to(write.path).as_posix(),)
            ):
                raise ValueError("A project asset's missing ancestor must contain only its primary file.")
        self._check_targets(tuple(write.path for write in writes))
        for write in writes:
            required = 0o400 if isinstance(write.content, bytes) else 0o500
            if write.mode is not None and (write.mode & ~0o777 or write.mode & required != required):
                raise ValueError("Unsupported publication mode.")
        with self._open_storage(exclusive=True) as storage, self._open_root() as root, ExitStack() as stack:
            if self._pending(storage):
                raise _recovery()
            marker = _marker(root)
            parents: list[int] = []
            originals: list[_Object | None] = []
            for write in writes:
                try:
                    parent = stack.enter_context(_parent(root, write.path, user_store=self._user_store))
                except OSError:
                    raise _stale() from None
                if _identity(parent) != write.parent:
                    raise _stale()
                if write.expected is None:
                    if _entry(parent, write.path.name) is not None:
                        raise MutationError("The publication target is occupied.", 409, code="collision")
                    current = None
                else:
                    try:
                        current = _snapshot(parent, write.path.name)
                    except (OSError, MutationError):
                        raise _stale() from None
                if purpose == "project_asset_edit" and current is not None and not stat.S_ISREG(current.mode):
                    raise _stale()
                if (current.stamp if current else None) != write.expected:
                    raise _stale()
                if write.expected_mode is not None and (
                    current is None or stat.S_IMODE(current.mode) != write.expected_mode
                ):
                    raise _stale()
                parents.append(parent)
                originals.append(current)

            transaction_id = uuid4()
            tx = stack.enter_context(_directory(storage, transaction_id.hex, create=True))
            _preflight(rename, tx, tuple(parents))
            steps = tuple(
                _Step(write.path.as_posix(), write.parent, before, _stage(tx, str(index), write))
                for index, (write, before) in enumerate(zip(writes, originals, strict=True))
            )
            intent = _Intent(
                1, purpose, before_publish is not None, self._root_identity, marker,
                self._storage_identity, _identity(tx), steps, tuple(path.as_posix() for path in logical_paths),
            )
            journal = _INTENT.dump_json(intent)
            if len(journal) > _JOURNAL_LIMIT:
                raise ValueError("Publication intent exceeds the journal size limit.")
            try:
                os.fsync(tx)
                os.fsync(storage)
                _write(tx, "intent.tmp", journal)
                rename(tx, "intent.tmp", tx, f"intent-{hashlib.sha256(journal).hexdigest()}", exchange=False)
                os.fsync(tx)
            except OSError:
                raise _recovery() from None
            self._resume(rename, storage, root, tx, transaction_id, intent, tuple(parents), before_publish=before_publish)
        return transaction_id

    def recover(
        self, transaction_id: UUID, *,
        confirm_published: frozenset[PurePosixPath] | None = None,
        confirm_logical_paths: tuple[PurePosixPath, ...] = (),
        purpose: PublicationPurpose = "asset_transfer",
    ) -> None:
        """Resume an interrupted transaction only when both sides match known objects."""
        if purpose == "project_asset_edit":
            # Project edits can only be finalized through the confirmation path.
            raise _recovery()
        rename = _NativeRename()
        try:
            with (
                self._open_storage(exclusive=True) as storage, self._open_root() as root,
                _directory(storage, transaction_id.hex) as tx, ExitStack() as stack,
            ):
                intent = self._load(tx)
                if intent.purpose != purpose:
                    raise _recovery()
                if purpose == "user_import" and (
                    tuple(path.as_posix() for path in confirm_logical_paths) != intent.logical_paths
                ):
                    raise _recovery()
                if purpose == "copy_preferences" and (
                    confirm_published is None or len(intent.steps) != 1
                    or PurePosixPath(intent.steps[0].path) not in confirm_published
                ):
                    raise _recovery()
                if self._complete(tx):
                    return
                parents = tuple(
                    stack.enter_context(_parent(root, PurePosixPath(step.path), user_store=self._user_store))
                    for step in intent.steps
                )
                # Verify the entire state before creating probes or publishing.
                self._reachable(storage, root, tx, transaction_id, intent, parents)
                prefix = self._prefix(tx, intent, parents)
                # Source and Git guards are tied to a live preview. After a
                # restart, confirm fully published work without replaying it.
                if intent.guarded and prefix != len(intent.steps):
                    raise _recovery()
                _preflight(rename, tx, parents)
                os.fsync(storage)
                os.fsync(tx)
                self._resume(rename, storage, root, tx, transaction_id, intent, parents)
        except (OSError, ValueError, MutationError):
            raise _recovery() from None

    @contextmanager
    def _open_storage(self, *, exclusive: bool = False) -> Iterator[int]:
        with _open_absolute(self._storage) as fd:
            info = os.fstat(fd)
            if (
                FileIdentity.from_stat(info) != self._storage_identity
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700
            ):
                raise _recovery()
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            with _open_absolute(self._storage) as current:
                if _identity(current) != _identity(fd):
                    raise _recovery()
            yield fd  # Closing the descriptor releases the lock.

    @contextmanager
    def _open_root(self) -> Iterator[int]:
        with _open_absolute(self._root) as fd:
            if _identity(fd) != self._root_identity:
                raise _recovery()
            yield fd

    @staticmethod
    def _complete(tx: int) -> bool:
        marker = _entry(tx, "complete")
        if marker is None:
            return False
        if not stat.S_ISREG(marker.st_mode) or marker.st_size != 0 or marker.st_nlink != 1:
            raise _recovery()
        return True

    def _pending(self, storage: int) -> tuple[UUID, ...]:
        result = []
        for name in os.listdir(storage):
            try:
                transaction_id = UUID(hex=name)
            except ValueError:
                continue
            if name != transaction_id.hex:
                continue
            try:
                with _directory(storage, name) as tx:
                    if self._complete(tx):
                        self._load(tx, completed_project=self._project)
                        continue
            except (OSError, ValueError, MutationError):
                pass
            result.append(transaction_id)
        return tuple(sorted(result))

    def _load(self, tx: int, *, completed_project: bool = False) -> _Intent:
        info = os.fstat(tx)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise _recovery()
        names = [name for name in os.listdir(tx) if _INTENT_NAME.fullmatch(name)]
        if len(names) != 1:
            raise _recovery()
        probe = probe_file(tx, PurePosixPath(names[0]), max_bytes=_JOURNAL_LIMIT)
        if probe is None or probe.stamp.digest != "sha256:" + names[0][len("intent-"):]:
            raise _recovery()
        intent = _INTENT.validate_json(probe.content, strict=True)
        saved = (intent.root, intent.storage, intent.transaction)
        current = (self._root_identity, self._storage_identity, _identity(tx))
        # Only the read-only scan of completed project journals may accept a
        # consistent device remap. Review, confirmation, and replay remain exact.
        completed_remap = completed_project and all(
            old.device == intent.root.device and new.device == self._root_identity.device
            and old.birth_ns is not None and old == replace(new, device=old.device)
            for old, new in zip(saved, current, strict=True)
        )
        if intent.version != 1 or (saved != current and not completed_remap) or not 0 < len(intent.steps) <= _MAX_STEPS:
            raise _recovery()
        paths = tuple(PurePosixPath(step.path) for step in intent.steps)
        self._check_targets(paths)
        logical_paths = tuple(PurePosixPath(path) for path in intent.logical_paths)
        if tuple(path.as_posix() for path in logical_paths) != intent.logical_paths:
            raise _recovery()
        self._check_logical_paths(intent.purpose, logical_paths, paths)
        if intent.purpose == "user_import" and (not intent.guarded or any(step.before is not None for step in intent.steps)):
            raise _recovery()
        if intent.purpose == "project_asset_edit":
            step, = intent.steps
            if not intent.guarded:
                raise _recovery()
            if paths == logical_paths:
                if not stat.S_ISREG(step.candidate.mode) or (step.before is not None and not stat.S_ISREG(step.before.mode)):
                    raise _recovery()
            elif step.before is not None or not stat.S_ISDIR(step.candidate.mode):
                raise _recovery()
        for path, step in zip(paths, intent.steps, strict=True):
            if path.as_posix() != step.path or not _DIGEST.fullmatch(step.candidate.stamp.digest):
                raise _recovery()
            if step.before is not None and not _DIGEST.fullmatch(step.before.stamp.digest):
                raise _recovery()
        return intent

    def _check_logical_paths(
        self, purpose: PublicationPurpose, logical: tuple[PurePosixPath, ...], physical: tuple[PurePosixPath, ...],
    ) -> None:
        if purpose == "project_asset_edit":
            if len(logical) != 1 or len(physical) != 1 or not known_project_edit_target(physical[0], logical[0]):
                raise ValueError("Project asset edits require one canonical primary target.")
            self._check_targets(logical)
            return
        if purpose != "user_import":
            if logical:
                raise ValueError("This publication does not use separate logical targets.")
            return
        if len(logical) != 2 or len(physical) != 2:
            raise ValueError("User import requires an asset and receipt.")
        self._check_targets(logical)
        if any(not target.is_relative_to(entry) for target, entry in zip(logical, physical, strict=True)):
            raise ValueError("User import targets must be contained in their publication entries.")

    def _reachable(
        self, storage: int, root: int, tx: int, transaction_id: UUID,
        intent: _Intent, parents: tuple[int, ...],
    ) -> None:
        with (
            _open_absolute(self._storage) as current_storage, self._open_root() as current_root,
            _directory(current_storage, transaction_id.hex) as current_tx,
        ):
            if (
                _identity(current_storage) != _identity(storage) or _identity(storage) != intent.storage
                or stat.S_IMODE(os.fstat(storage).st_mode) != 0o700
                or os.fstat(storage).st_uid != os.geteuid()
                or _identity(current_tx) != _identity(tx) or _identity(tx) != intent.transaction
                or stat.S_IMODE(os.fstat(tx).st_mode) != 0o700 or os.fstat(tx).st_uid != os.geteuid()
                or _identity(current_root) != _identity(root) or _marker(current_root) != intent.marker
            ):
                raise _recovery()
            for step, parent in zip(intent.steps, parents, strict=True):
                path = PurePosixPath(step.path)
                canonical = intent.purpose == "project_asset_edit"
                with _parent(current_root, path, canonical=canonical, user_store=self._user_store) as current:
                    if _identity(current) != step.parent or _identity(parent) != step.parent:
                        raise _recovery()
                    if canonical:
                        _check_spelling(current, path.name)

    @staticmethod
    def _prefix(tx: int, intent: _Intent, parents: tuple[int, ...]) -> int:
        prefix = 0
        for index, (step, parent) in enumerate(zip(intent.steps, parents, strict=True)):
            path = PurePosixPath(step.path)
            only_member = None
            if intent.purpose == "project_asset_edit" and step.path != intent.logical_paths[0]:
                only_member = PurePosixPath(intent.logical_paths[0]).relative_to(path).as_posix()
            live = _snapshot(parent, path.name, only_member=only_member)
            slot = _snapshot(tx, str(index), only_member=only_member)
            if live == step.candidate and slot == step.before and prefix == index:
                prefix += 1
            elif live != step.before or slot != step.candidate:
                raise _recovery()
        return prefix

    def _resume(
        self, rename: _NativeRename, storage: int, root: int, tx: int, transaction_id: UUID,
        intent: _Intent, parents: tuple[int, ...], *,
        before_publish: Callable[[PurePosixPath], None] | None = None,
    ) -> None:
        publisher = _NativePublisher(rename)
        try:
            self._reachable(storage, root, tx, transaction_id, intent, parents)
            prefix = self._prefix(tx, intent, parents)
            # A restart after rename may have happened before either directory synced.
            for parent in parents[:prefix]:
                os.fsync(parent)
            os.fsync(tx)
            for index in range(prefix, len(intent.steps)):
                if self._prefix(tx, intent, parents) != index:
                    raise _recovery()
                self._reachable(storage, root, tx, transaction_id, intent, parents)
                step = intent.steps[index]
                path = PurePosixPath(step.path)
                if before_publish is not None:
                    before_publish(path)
                    self._reachable(storage, root, tx, transaction_id, intent, parents)
                result = publisher.publish(
                    parent_fd=parents[index], target_name=path.name,
                    staging_fd=tx, staged_name=str(index), staged=step.candidate.stamp,
                    expected=step.before.stamp if step.before else None,
                )
                # Sync both directory entries even when exchange found an unexpected object.
                os.fsync(parents[index])
                os.fsync(tx)
                self._reachable(storage, root, tx, transaction_id, intent, parents)
                if result.outcome != "published":
                    raise _recovery()
            if self._prefix(tx, intent, parents) != len(intent.steps):
                raise _recovery()
            self._reachable(storage, root, tx, transaction_id, intent, parents)
            _write(tx, "complete", b"")
            os.fsync(tx)
        except (OSError, ValueError, MutationError):
            raise _recovery() from None
