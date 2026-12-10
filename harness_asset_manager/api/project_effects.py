"""Construction and storage boundaries for optional local project effects."""

from __future__ import annotations

import os
import stat
from contextlib import ExitStack
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from pathlib import Path
from typing import Callable, cast
from uuid import UUID

from fastapi import Request

from harness_asset_manager.application import BackendContainer
from harness_asset_manager.application.projects.filesystem import _NativeRename
from harness_asset_manager.application.projects.preference_transactions import (
    PreferenceTransactions,
)
from harness_asset_manager.application.projects.preferences import (
    ProjectPreferencesService,
)
from harness_asset_manager.application.projects.publication_storage import (
    PublicationStorage,
    verify_project_preference_candidate,
)
from harness_asset_manager.application.projects.registry import (
    FileIdentity,
    open_directory,
)
from harness_asset_manager.application.projects.user_import_publication import (
    JournaledUserImportPublication,
    publication_locks,
)
from harness_asset_manager.application.projects.user_imports import ProjectUserImports
from harness_asset_manager.errors import MutationError


@dataclass(frozen=True)
class ProjectEffects:
    storage: PublicationStorage
    imports: ProjectUserImports | None
    preferences: ProjectPreferencesService | None


def project_effects_for(request: Request, container: BackendContainer) -> ProjectEffects | None:
    provider = cast(
        Callable[[BackendContainer], ProjectEffects | None] | None,
        getattr(request.app.state, "get_project_effects", None),
    )
    return provider(container) if provider is not None else None


def native_publication_available() -> bool:
    try:
        _NativeRename()
    except MutationError:
        return False
    return True


def build_user_imports(container: BackendContainer, local: Path) -> ProjectUserImports | None:
    data = container.paths.data_dir
    if not data.is_absolute() or ".." in data.parts:
        return None
    root = Path(os.path.commonpath((data, local)))
    if root == Path(root.anchor):
        return None
    try:
        with open_directory(root) as fd:
            identity = FileIdentity.from_stat(os.fstat(fd))
        _verify_import_parent(root, identity, data, user_store_root=data)
        _verify_import_parent(root, identity, local, allow_missing=True)
        with open_directory(data) as fd:
            data_identity = FileIdentity.from_stat(os.fstat(fd))
    except (OSError, ValueError):
        return None

    storage = PublicationStorage(local)
    receipt_root = local / "user-import-receipts"
    store_key = None if data.resolve() == container.paths.default_data_dir.resolve() else sha256(os.fsencode(data.resolve())).hexdigest()
    receipts = receipt_root if store_key is None else receipt_root / f"store-{store_key}"
    publication = JournaledUserImportPublication(
        root, partial(storage.user_import_journal, root, identity, store_key=store_key, user_store=(data, data_identity)),
        pending=partial(storage.pending_user_imports, root, identity, store_key=store_key),
    )

    def prepare(asset: Path, receipt: Path, locks: tuple[Path, ...]) -> None:
        lock_parents = {lock.parent for lock in locks}
        try:
            for parent in (asset.parent, *lock_parents):
                _verify_import_parent(root, identity, parent, allow_missing=True, user_store_root=data)
            _verify_import_parent(root, identity, receipt.parent, allow_missing=True)
            for parent in sorted(lock_parents):
                _verify_import_parent(root, identity, parent, create_from=data, user_store_root=data)
            _verify_import_parent(root, identity, receipt.parent, create_from=receipt_root, private_from=receipt_root)
        except (OSError, ValueError):
            raise MutationError(
                "User import storage requires direct, same-filesystem directories.",
                503, code="unsafe_storage",
            ) from None

    return ProjectUserImports(
        container.projects, container.skills_store, container.agents_store, container.slash_command_store,
        kernel=container.harness_kernel, agent_ledger=container.agents_reconcile.ledger,
        agent_reconcile_lock=container.paths.agents_reconcile_lock_path,
        command_sync_state=container.slash_command_sync_state, shared_data_dir=data,
        local_receipts=receipts, publication=publication, prepare=prepare,
    )


def _verify_import_parent(
    root: Path, identity: FileIdentity, parent: Path, *,
    allow_missing: bool = False, create_from: Path | None = None, private_from: Path | None = None,
    user_store_root: Path | None = None,
) -> None:
    """Walk trusted store paths and prepare only the directories a lock or receipt needs."""
    with ExitStack() as stack:
        fd = stack.enter_context(open_directory(root))
        if FileIdentity.from_stat(os.fstat(fd)) != identity:
            raise ValueError("The import root changed.")
        current = root
        for part in parent.relative_to(root).parts:
            current /= part
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if create_from is None or not current.is_relative_to(create_from):
                    if allow_missing:
                        return
                    raise
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                else:
                    os.fsync(fd)
                child = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, child)
            info = os.fstat(child)
            reachable = os.stat(part, dir_fd=fd, follow_symlinks=False)
            if info.st_dev != identity.device or FileIdentity.from_stat(info) != FileIdentity.from_stat(reachable):
                raise ValueError("The import path changed or crosses filesystems.")
            if private_from is not None and current.is_relative_to(private_from) and (
                info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700
            ):
                raise ValueError("The import receipt directory is not private.")
            # The configured User library can itself be version controlled.
            # Never extend that exception to nested checkouts or private state.
            if current != user_store_root:
                try:
                    os.stat(".git", dir_fd=child, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise ValueError("The import path overlaps a checkout.")
            fd = child


def build_preference_copies(container: BackendContainer, storage: PublicationStorage) -> ProjectPreferencesService:
    return ProjectPreferencesService(
        container.projects, container.harness_kernel, audit=container.mutation_audit,
        transactions=PreferenceTransactions(
            storage.journal_for,
            verify_project=partial(verify_project_preference_candidate, container.projects),
            lock_user_settings=lambda path, identity: publication_locks(
                (path.with_suffix(path.suffix + ".lock"),), expected_parent=identity,
            ),
        ),
    )


def require_preference_journals_ready(
    container: BackendContainer, storage: PublicationStorage, project_ids: tuple[UUID | None, ...],
) -> None:
    for project_id in project_ids:
        if project_id is None:
            root = container.harness_kernel.context.home
            try:
                with open_directory(root) as fd:
                    identity = FileIdentity.from_stat(os.fstat(fd))
            except (OSError, ValueError):
                raise MutationError("The Claude User settings root is unavailable.", 422) from None
        else:
            project = container.projects.get(project_id)
            with container.projects.open_checkout(project_id, "claude", "configs"):
                root, identity = project.root, project.identity.root
        if storage.pending(project_id, root, identity):
            raise MutationError("Settings publication requires recovery.", 409, code="recovery_required")
