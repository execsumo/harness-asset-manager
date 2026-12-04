from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request

from harness_asset_manager.application import BackendContainer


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


def get_frontend_dist(request: Request) -> Path | None:
    return request.app.state.frontend_dist  # type: ignore[no-any-return]
