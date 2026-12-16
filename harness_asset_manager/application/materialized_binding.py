"""Ownership for native bindings that require a real directory, not a symlink."""
from __future__ import annotations

import hashlib
import shutil
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable
from uuid import uuid4

from harness_asset_manager.atomic_files import atomic_write_text, file_lock
from harness_asset_manager.errors import MutationError
from harness_asset_manager.hashing import hash_file

MARKER = ".harnessam-binding"


def directory_revision(root: Path) -> str:
    digest = hashlib.sha256()

    def walk(directory: Path) -> None:
        for child in sorted(directory.iterdir()):
            if child == root / MARKER:
                continue
            mode = child.lstat().st_mode
            if stat.S_ISDIR(mode):
                value = "directory"
            elif stat.S_ISREG(mode):
                value = hash_file(child)
            else:
                raise MutationError(f"Native bindings require regular files and directories: {child}", status=409)
            digest.update(repr((child.relative_to(root).as_posix(), value)).encode("utf-8"))
            if stat.S_ISDIR(mode):
                walk(child)

    if root.is_symlink() or not root.is_dir():
        raise MutationError(f"Not a real directory: {root}", status=409)
    walk(root)
    return digest.hexdigest()


class MaterializedBinding:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.marker = path / MARKER
        self.lock = path.parent / f".{path.name}.harnessam.lock"

    def marked(self) -> bool:
        return not self.path.is_symlink() and not self.marker.is_symlink() and self.marker.is_file()

    def require_clean(self) -> str:
        if not self.marked():
            raise MutationError(f"{self.path} is not managed by Harness Asset Manager", status=409)
        revision = directory_revision(self.path)
        try:
            recorded = self.marker.read_text(encoding="ascii")
        except (OSError, ValueError) as error:
            raise MutationError(f"Unable to verify ownership of {self.path}", status=409) from error
        if recorded != revision:
            raise MutationError(f"{self.path} was edited outside HAM; leaving it in place", status=409)
        return revision

    def write(self, populate: Callable[[Path], None], *, adopt: bool = False) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(self.lock), TemporaryDirectory(prefix=".harnessam-", dir=self.path.parent) as tmp:
            existing = self.path.exists() or self.path.is_symlink()
            before = (directory_revision(self.path) if adopt else self.require_clean()) if existing else None
            stage = Path(tmp) / "new"
            backup = self.path.with_name(f".{self.path.name}.harnessam-backup-{uuid4().hex}")
            stage.mkdir()
            populate(stage)
            revision = directory_revision(stage)
            if adopt:
                if before != revision:
                    raise MutationError(f"{self.path} does not match the captured copy", status=409)
                self._claim_locked(revision)
                return
            if before == revision:
                return
            (stage / MARKER).write_text(revision, encoding="ascii")
            if existing:
                if directory_revision(self.path) != before:
                    raise MutationError(f"{self.path} changed during installation", status=409)
                self.path.rename(backup)
            try:
                stage.rename(self.path)
            except OSError:
                if existing and not (self.path.exists() or self.path.is_symlink()):
                    backup.rename(self.path)
                raise
            if existing:
                shutil.rmtree(backup)

    def claim(self, expected_revision: str) -> None:
        with file_lock(self.lock):
            self._claim_locked(expected_revision)

    def _claim_locked(self, expected_revision: str) -> None:
        if self.marker.exists() or self.marker.is_symlink() or directory_revision(self.path) != expected_revision:
            raise MutationError(f"{self.path} changed before it could be adopted", status=409)
        atomic_write_text(self.marker, expected_revision)

    def remove(self, *, keep_copy: bool = False) -> None:
        if not self.path.exists() and not self.path.is_symlink():
            return
        with file_lock(self.lock):
            if keep_copy:
                if self.marked():
                    self.marker.unlink()
                return
            self.require_clean()
            shutil.rmtree(self.path)
