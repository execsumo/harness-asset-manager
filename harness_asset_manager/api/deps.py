from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Annotated, cast

from anyio import CapacityLimiter, to_thread
from fastapi import Depends, FastAPI, Request

from harness_asset_manager.application import BackendContainer
from harness_asset_manager.atomic_files import file_lock
from harness_asset_manager.errors import MutationError


def store_config_stamp(container: BackendContainer) -> tuple[bool, int, int]:
    """Return ``(exists, mtime_ns, size)`` for the device-local ``store.json`` pointer."""
    path = container.paths.store_config_path
    try:
        stat = path.stat()
    except OSError:
        return (False, 0, 0)
    return (True, stat.st_mtime_ns, stat.st_size)


def reload_app_container(app: FastAPI) -> BackendContainer:
    """Rebuild the app's ``BackendContainer`` after a store location change."""
    holder = getattr(app.state, "container_holder", None)
    old_container: BackendContainer = holder[1] if holder is not None else app.state.container
    new_container = old_container.rebuild()
    new_stamp = store_config_stamp(new_container)
    app.state.container_holder = (new_stamp, new_container)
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
    holder = getattr(request.app.state, "container_holder", None)
    active: BackendContainer = request.app.state.container
    if holder is not None and holder[1] is active and active.paths.store_source not in ("env", "state_dir"):
        if store_config_stamp(active) != holder[0]:
            raise MutationError("The User store changed. Refresh the active store first.", 409, code="stale_preview")
    return active


def get_user_read_container(request: Request, snapshot: bool = False) -> BackendContainer:
    return get_snapshot_container(request) if snapshot else get_container(request)


def get_frontend_dist(request: Request) -> Path | None:
    return request.app.state.frontend_dist  # type: ignore[no-any-return]


async def _stable_project_store(
    request: Request, container: Annotated[BackendContainer, Depends(get_container)],
) -> AsyncIterator[BackendContainer]:
    if container.paths.store_source in ("env", "state_dir"):
        yield container
        return
    # Store relocation uses this lock in both the Settings API and the CLI.
    lock = file_lock(container.paths.state_dir / "store-relocate.lock")
    limiter = cast(CapacityLimiter, request.app.state.project_store_lock_workers)
    await to_thread.run_sync(lock.__enter__, limiter=limiter)
    try:
        stamp, active = request.app.state.container_holder
        if active is not container or store_config_stamp(container) != stamp:
            raise MutationError("The User store changed. Review the operation again.", 409, code="stale_preview")
        yield container
    finally:
        lock.__exit__(None, None, None)


StableProjectStore = Annotated[BackendContainer, Depends(_stable_project_store)]
