from __future__ import annotations

import hashlib
import secrets
import stat
from collections.abc import AsyncIterator, Iterator
from contextlib import ExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Annotated, Callable, Literal, TypeVar, cast

from anyio import CapacityLimiter, to_thread
from fastapi import Depends, FastAPI, Header, Request, Response

from harness_asset_manager.application import BackendContainer
from harness_asset_manager.atomic_files import file_lock
from harness_asset_manager.errors import MutationError

_T = TypeVar("_T")
_STORE_LOCK_TIMEOUT = 5.0
USER_STORE_REVISION_HEADER = "X-HAM-User-Store-Revision"
_StoreConfigStamp = tuple[int, int, int, int, int] | Literal["missing", "unavailable"]
_StoreRootIdentity = tuple[int, int, int | float | None]


def _store_root_identity(container: BackendContainer) -> _StoreRootIdentity | None:
    # stat follows symlinks in the root path. Directory mtime and ctime are
    # unsuitable because ordinary writes can update them.
    try:
        root = container.paths.data_dir.stat()
    except OSError:
        return None
    if not stat.S_ISDIR(root.st_mode):
        return None
    birthtime = getattr(root, "st_birthtime_ns", getattr(root, "st_birthtime", None))
    return (root.st_dev, root.st_ino, birthtime)


@dataclass(frozen=True)
class ContainerGeneration:
    stamp: _StoreConfigStamp
    container: BackendContainer
    root_identity: _StoreRootIdentity | None
    revision: str

    @classmethod
    def capture(cls, stamp: _StoreConfigStamp, container: BackendContainer) -> ContainerGeneration:
        root_identity = _store_root_identity(container)
        revision = hashlib.sha256(secrets.token_bytes() + repr(root_identity).encode()).hexdigest()
        return cls(stamp, container, root_identity, revision)


def store_config_stamp(container: BackendContainer) -> _StoreConfigStamp:
    """Identify the current generation of the device-local store pointer."""
    try:
        stat = container.paths.store_config_path.stat()
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unavailable"
    return (stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_mtime_ns, stat.st_size)


def reload_app_container(app: FastAPI) -> BackendContainer:
    """Rebuild the app's ``BackendContainer`` after a store location change."""
    holder = getattr(app.state, "container_holder", None)
    old_container: BackendContainer = holder.container if holder is not None else app.state.container
    # Stamp before the rebuild so a concurrent pointer change cannot certify
    # a container that was built from the previous store.
    stamp = store_config_stamp(old_container)
    new_container = old_container.rebuild()
    app.state.container_holder = ContainerGeneration.capture(stamp, new_container)
    app.state.container = new_container
    if getattr(old_container, "_owns_marketplace_catalog", False):
        try:
            old_container.skills_marketplace_catalog.close()
        except Exception:  # pragma: no cover - shutdown cleanup is best-effort
            pass
    return new_container


def get_container(request: Request) -> BackendContainer:
    app = request.app
    holder = getattr(app.state, "container_holder", None)
    if holder is None or holder.container is not app.state.container:
        return app.state.container  # type: ignore[no-any-return]
    stamp, container = holder.stamp, holder.container
    if container.paths.store_source in ("state_dir", "env"):
        return container  # type: ignore[no-any-return]
    if store_config_stamp(container) == stamp:
        return container  # type: ignore[no-any-return]
    lock = getattr(app.state, "container_reload_lock", None)
    if lock is None:
        return reload_app_container(app)
    with lock:
        holder = app.state.container_holder
        stamp, container = holder.stamp, holder.container
        if container.paths.store_source in ("state_dir", "env"):
            return container  # type: ignore[no-any-return]
        if store_config_stamp(container) == stamp:
            return container  # type: ignore[no-any-return]
        return reload_app_container(app)


def get_snapshot_container(request: Request) -> BackendContainer:
    """Use the active container without running store migrations during a read."""
    state = request.app.state
    holder = getattr(state, "container_holder", None)
    active: BackendContainer = state.container
    if holder is not None:
        if holder.container is not active:
            raise _stale_snapshot()
        if active.paths.store_source not in ("env", "state_dir"):
            stamp = store_config_stamp(active)
            if stamp == "unavailable" or stamp != holder.stamp:
                raise _stale_snapshot()
    return active


def _stale_snapshot() -> MutationError:
    return MutationError("The User store changed. Refresh the active store first.", 409, code="stale_preview")


def _project_snapshot(
    request: Request, container: Annotated[BackendContainer, Depends(get_snapshot_container)],
) -> Iterator[BackendContainer]:
    yield container
    if get_snapshot_container(request) is not container:
        raise _stale_snapshot()


ProjectSnapshotContainer = Annotated[BackendContainer, Depends(_project_snapshot, scope="function")]


def _user_store_generation(request: Request) -> ContainerGeneration:
    active = get_snapshot_container(request)
    holder: ContainerGeneration | None = getattr(request.app.state, "container_holder", None)
    if (
        holder is None or holder.container is not active
        or holder.root_identity is None or holder.root_identity != _store_root_identity(active)
    ):
        raise _stale_snapshot()
    return holder


def get_user_read_container(request: Request, response: Response, snapshot: bool = False) -> BackendContainer:
    if not snapshot:
        return get_container(request)
    holder = _user_store_generation(request)
    response.headers[USER_STORE_REVISION_HEADER] = holder.revision
    return holder.container


def get_frontend_dist(request: Request) -> Path | None:
    return request.app.state.frontend_dist  # type: ignore[no-any-return]


@asynccontextmanager
async def _hold_store_locks(request: Request, lock_store: Callable[[ExitStack], _T]) -> AsyncIterator[_T]:
    handoff = Lock()
    cancelled = False
    locks = ExitStack()

    def acquire() -> _T:
        # A single worker acquires the locks in order and owns them until
        # handoff. If the request is cancelled first, the worker releases them.
        with ExitStack() as acquired:
            result = lock_store(acquired)
            with handoff:
                if not cancelled:
                    locks.enter_context(acquired.pop_all())
            return result

    try:
        yield await run_project_registry_mutation(request, acquire)
    finally:
        with handoff:
            cancelled = True
        locks.close()


def _lock_store_relocation(container: BackendContainer, locks: ExitStack) -> None:
    # Settings and the CLI use the same backing lock for store relocation.
    try:
        locks.enter_context(file_lock(
            container.paths.state_dir / "store-relocate.lock", timeout=_STORE_LOCK_TIMEOUT,
        ))
    except OSError:
        raise MutationError("The User store is busy or unavailable. Review the operation again.", 503) from None


def _lock_project_store(request: Request, container: BackendContainer, locks: ExitStack) -> None:
    if container.paths.store_source not in ("env", "state_dir"):
        _lock_store_relocation(container, locks)
        holder: ContainerGeneration = request.app.state.container_holder
        if holder.container is not container or store_config_stamp(container) != holder.stamp:
            raise MutationError("The User store changed. Review the operation again.", 409, code="stale_preview")
    locks.enter_context(container.projects.publication_lock())


async def run_project_registry_mutation(request: Request, operation: Callable[[], _T]) -> _T:
    """Keep relocation and registry lock waits out of the general ASGI worker pool."""
    limiter = cast(CapacityLimiter, request.app.state.project_store_lock_workers)
    return await to_thread.run_sync(operation, limiter=limiter)


async def _stable_project_store(
    request: Request, container: Annotated[BackendContainer, Depends(get_container)],
) -> AsyncIterator[BackendContainer]:
    async with _hold_store_locks(request, lambda locks: _lock_project_store(request, container, locks)):
        yield container


def _lock_user_store(request: Request, revision: str, locks: ExitStack) -> BackendContainer:
    holder = _user_store_generation(request)
    if not secrets.compare_digest(revision.encode(), holder.revision.encode()):
        raise _stale_snapshot()
    _lock_store_relocation(holder.container, locks)
    # A relocation can finish while this request is waiting for the lock.
    # Recheck the original generation, and never hot-reload a guarded draft.
    if _user_store_generation(request) is not holder:
        raise _stale_snapshot()
    return holder.container


async def _guarded_user_write(
    request: Request,
    revision: Annotated[str | None, Header(alias=USER_STORE_REVISION_HEADER)] = None,
) -> AsyncIterator[BackendContainer]:
    if revision is None:
        yield await to_thread.run_sync(get_container, request)
        return

    async with _hold_store_locks(request, lambda locks: _lock_user_store(request, revision, locks)) as container:
        yield container


StableProjectStore = Annotated[BackendContainer, Depends(_stable_project_store)]
GuardedUserWrite = Annotated[BackendContainer, Depends(_guarded_user_write, scope="function")]
