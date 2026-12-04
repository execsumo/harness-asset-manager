from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import ExitStack
from pathlib import Path
from threading import Lock
from typing import Annotated, Callable, Literal, TypeVar, cast

from anyio import CapacityLimiter, to_thread
from fastapi import Depends, FastAPI, Request

from harness_asset_manager.application import BackendContainer
from harness_asset_manager.atomic_files import file_lock
from harness_asset_manager.errors import MutationError

_T = TypeVar("_T")
_STORE_LOCK_TIMEOUT = 5.0
_StoreConfigStamp = tuple[int, int, int, int, int] | Literal["missing", "unavailable"]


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
    old_container: BackendContainer = holder[1] if holder is not None else app.state.container
    # Stamp before the rebuild so a concurrent pointer change cannot certify
    # a container that was built from the previous store.
    stamp = store_config_stamp(old_container)
    new_container = old_container.rebuild()
    app.state.container_holder = (stamp, new_container)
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
    if holder is None or holder[1] is not app.state.container:
        return app.state.container  # type: ignore[no-any-return]
    stamp, container = holder
    if container.paths.store_source in ("state_dir", "env"):
        return container  # type: ignore[no-any-return]
    if store_config_stamp(container) == stamp:
        return container  # type: ignore[no-any-return]
    lock = getattr(app.state, "container_reload_lock", None)
    if lock is None:
        return reload_app_container(app)
    with lock:
        holder = app.state.container_holder
        stamp, container = holder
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
        if holder[1] is not active:
            raise _stale_snapshot()
        if active.paths.store_source not in ("env", "state_dir"):
            stamp = store_config_stamp(active)
            if stamp == "unavailable" or stamp != holder[0]:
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


def get_user_read_container(request: Request, snapshot: bool = False) -> BackendContainer:
    return get_snapshot_container(request) if snapshot else get_container(request)


def get_frontend_dist(request: Request) -> Path | None:
    return request.app.state.frontend_dist  # type: ignore[no-any-return]


async def _stable_project_store(
    request: Request, container: Annotated[BackendContainer, Depends(get_container)],
) -> AsyncIterator[BackendContainer]:
    handoff = Lock()
    cancelled = False
    locks = ExitStack()

    def acquire() -> None:
        # A single worker acquires both locks in order and owns them until
        # handoff. If the request is cancelled first, the worker releases them.
        with ExitStack() as acquired:
            _lock_project_store(request, container, acquired)
            with handoff:
                if not cancelled:
                    locks.enter_context(acquired.pop_all())

    try:
        await run_project_registry_mutation(request, acquire)
        yield container
    finally:
        with handoff:
            cancelled = True
        locks.close()


def _lock_project_store(request: Request, container: BackendContainer, locks: ExitStack) -> None:
    if container.paths.store_source not in ("env", "state_dir"):
        # Settings and the CLI use the same backing lock for store relocation.
        try:
            locks.enter_context(file_lock(
                container.paths.state_dir / "store-relocate.lock", timeout=_STORE_LOCK_TIMEOUT,
            ))
        except TimeoutError:
            raise MutationError("The User store is busy. Review the operation again.", 503) from None
        stamp, active = request.app.state.container_holder
        if active is not container or store_config_stamp(container) != stamp:
            raise MutationError("The User store changed. Review the operation again.", 409, code="stale_preview")
    locks.enter_context(container.projects.publication_lock())


async def run_project_registry_mutation(request: Request, operation: Callable[[], _T]) -> _T:
    """Keep registry lock waits out of the general ASGI worker pool."""
    limiter = cast(CapacityLimiter, request.app.state.project_store_lock_workers)
    return await to_thread.run_sync(operation, limiter=limiter)


StableProjectStore = Annotated[BackendContainer, Depends(_stable_project_store)]
