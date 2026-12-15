"""Private, same-device storage for checkout and User publication journals."""
from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import UUID

from harness_asset_manager.errors import MutationError

from .filesystem import JournaledPublisher
from .git_portability import GitCandidate, validate_git_portability
from .registry import FileIdentity, ProjectRegistry, open_directory

_DIRECTORY = "project-publication"


class PublicationStorage:
    def __init__(self, local_directory: Path) -> None:
        self._local_directory = local_directory

    def journal_for(
        self, project_id: UUID | None, root: Path, root_identity: FileIdentity,
    ) -> JournaledPublisher:
        return self._journal("user" if project_id is None else project_id.hex, root, root_identity, project=project_id is not None)

    @contextmanager
    def existing_project_journal(
        self, project_id: UUID, root: Path, root_identity: FileIdentity,
    ) -> Iterator[JournaledPublisher]:
        """Open project recovery state without allocating new storage."""
        with self._open_scope(project_id.hex, root_identity, create=False) as (directory, identity):
            yield JournaledPublisher(root, root_identity, directory, identity, project=True)

    def user_import_journal(
        self, root: Path, root_identity: FileIdentity, *, store_key: str | None = None,
        user_store: tuple[Path, FileIdentity] | None = None,
    ) -> JournaledPublisher:
        with self._open_scope(_user_import_scope(store_key), root_identity, create=True) as (directory, identity):
            return JournaledPublisher(root, root_identity, directory, identity, user_store=user_store)

    def _journal(self, scope: str, root: Path, root_identity: FileIdentity, *, project: bool) -> JournaledPublisher:
        with self._open_scope(scope, root_identity, create=True) as (directory, identity):
            return JournaledPublisher(root, root_identity, directory, identity, project=project)

    def pending(
        self, project_id: UUID | None, root: Path, root_identity: FileIdentity,
    ) -> tuple[UUID, ...]:
        return self._pending("user" if project_id is None else project_id.hex, root, root_identity, project=project_id is not None)

    def pending_user_imports(self, root: Path, root_identity: FileIdentity, *, store_key: str | None = None) -> tuple[UUID, ...]:
        return self._pending(_user_import_scope(store_key), root, root_identity)

    def _pending(self, scope: str, root: Path, root_identity: FileIdentity, *, project: bool = False) -> tuple[UUID, ...]:
        with ExitStack() as stack:
            try:
                directory, identity = stack.enter_context(self._open_scope(scope, root_identity, create=False))
            except FileNotFoundError:
                return ()
            return JournaledPublisher(root, root_identity, directory, identity, project=project).pending()

    @contextmanager
    def _open_scope(
        self, scope: str, root_identity: FileIdentity, *, create: bool,
    ) -> Iterator[tuple[Path, FileIdentity]]:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        with ExitStack() as stack:
            try:
                fd = stack.enter_context(open_directory(self._local_directory))
                if create and os.fstat(fd).st_dev != root_identity.device:
                    raise MutationError("A same-filesystem recovery directory is unavailable.", 422)
                shared_device = None
                for name in (_DIRECTORY, scope):
                    if create:
                        try:
                            os.mkdir(name, 0o700, dir_fd=fd)
                        except FileExistsError:
                            pass
                        else:
                            os.fsync(fd)
                    fd = os.open(name, flags, dir_fd=fd)
                    stack.callback(os.close, fd)
                    info = os.fstat(fd)
                    if (
                        info.st_uid != os.geteuid()
                        or stat.S_IMODE(info.st_mode) != 0o700
                    ):
                        raise MutationError("Publication storage is not private and on the target filesystem.", 422)
                    if name == _DIRECTORY:
                        shared_device = info.st_dev
                    if (create or name == scope) and info.st_dev != root_identity.device:
                        raise MutationError("Publication storage is not on the target filesystem.", 422)
                if shared_device != root_identity.device:
                    raise MutationError("Publication storage is not on the target filesystem.", 422)
            except FileNotFoundError:
                if not create:
                    raise
                raise MutationError("Publication storage is unavailable.", 422) from None
            except (OSError, ValueError):
                raise MutationError("Publication storage could not be opened safely.", 422) from None
            yield self._local_directory / _DIRECTORY / scope, FileIdentity.from_stat(os.fstat(fd))


def _user_import_scope(store_key: str | None) -> str:
    if store_key is None:
        return "user-import"
    if len(store_key) != 64 or any(char not in "0123456789abcdef" for char in store_key):
        raise ValueError("Invalid User store identity.")
    return f"user-import-{store_key}"


def verify_project_preference_candidate(
    registry: ProjectRegistry, project_id: UUID, root: Path, candidate: GitCandidate,
) -> None:
    project = registry.get(project_id)
    if project.root != root:
        raise MutationError("The registered checkout changed.", 409, code="stale_preview")
    with registry.open_checkout(project_id, "claude", "configs"):
        validate_git_portability(root, (candidate,))
