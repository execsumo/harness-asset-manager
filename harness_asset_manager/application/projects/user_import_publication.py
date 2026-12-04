"""Use the native journal under the existing User asset family locks."""
from __future__ import annotations

import fcntl
import os
import stat
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path, PurePosixPath
from uuid import UUID

from harness_asset_manager.errors import MutationError

from .filesystem import JournaledPublisher
from .registry import FileIdentity, open_directory
from .user_imports import ImportPublicationPlan, ImportStage


class JournaledUserImportPublication:
    def __init__(
        self, root: Path, journal: Callable[[], JournaledPublisher], *, pending: Callable[[], tuple[UUID, ...]],
    ) -> None:
        self._root = root
        self._journal = journal
        self._pending = pending

    def pending(self) -> tuple[UUID, ...]:
        return self._pending()

    def apply(self, plan: ImportPublicationPlan, *, before_publish: Callable[[ImportStage], None]) -> UUID:
        try:
            writes = tuple(
                replace(entry.write, path=self._relative(entry.parent / entry.write.path))
                for entry in (plan.asset, plan.receipt)
            )
            logical = (self._relative(plan.asset.logical_path), self._relative(plan.receipt.logical_path))
            stages: dict[PurePosixPath, ImportStage] = {writes[0].path: "asset", writes[1].path: "receipt"}
            with publication_locks(plan.locks):
                return self._journal().apply(
                    writes, before_publish=lambda path: before_publish(stages[path]),
                    purpose="user_import", logical_paths=logical,
                )
        except (OSError, ValueError):
            raise MutationError("User import publication could not open its storage or locks.", 503) from None

    def confirm_published(
        self, transaction_id: UUID, *, asset: Path, receipt: Path, locks: tuple[Path, ...],
    ) -> None:
        try:
            logical = (self._relative(asset), self._relative(receipt))
            with publication_locks(locks):
                self._journal().recover(transaction_id, purpose="user_import", confirm_logical_paths=logical)
        except (OSError, ValueError):
            raise MutationError("User import requires recovery.", 409, code="recovery_required") from None

    def _relative(self, path: Path) -> PurePosixPath:
        relative = PurePosixPath(path.relative_to(self._root))
        if not relative.parts or ".." in relative.parts:
            raise ValueError("Expected a canonical publication target.")
        return relative


@contextmanager
def publication_locks(paths: tuple[Path, ...], *, expected_parent: FileIdentity | None = None) -> Iterator[None]:
    """Acquire the same advisory locks as existing User mutation services."""
    with ExitStack() as stack:
        for path in paths:
            parent = stack.enter_context(open_directory(path.parent))
            parent_identity = FileIdentity.from_stat(os.fstat(parent))
            if expected_parent is not None and parent_identity != expected_parent:
                raise MutationError("The settings directory changed after preview.", 409, code="stale_preview")
            descriptor = os.open(
                path.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent,
            )
            stack.callback(os.close, descriptor)
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                raise ValueError("User publication lock is not a regular single-link file.")
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            with open_directory(path.parent) as current:
                if (
                    FileIdentity.from_stat(os.fstat(current)) != parent_identity
                    or FileIdentity.from_stat(os.stat(path.name, dir_fd=current, follow_symlinks=False))
                    != FileIdentity.from_stat(opened)
                ):
                    raise ValueError("User publication lock changed.")
        yield
