from __future__ import annotations

import os
import secrets
import threading
from collections.abc import Callable
from pathlib import Path

from anyio import CapacityLimiter
from fastapi import FastAPI, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic.json_schema import models_json_schema

from harness_asset_manager.api.deps import store_config_stamp
from harness_asset_manager.api.schemas import ErrorResponse
from harness_asset_manager.api.schemas.projects import FUTURE_PROJECT_MODELS
from harness_asset_manager.application import BackendContainer
from harness_asset_manager.application.projects.publication_storage import (
    PublicationStorage,
)
from harness_asset_manager.application.projects.registry import registry_path
from harness_asset_manager.application.projects.transfers import (
    CanonicalUserSources,
    ProjectTransfers,
    build_project_transfers,
)
from harness_asset_manager.application.projects.write_settings import (
    ProjectWriteOptions,
)

from .errors import install_error_handlers
from .guards import (
    ApiTokenMiddleware,
    LoopbackOnlyMiddleware,
    ProjectLocalOnlyMiddleware,
)
from .project_effects import (
    ProjectEffects,
    build_preference_copies,
    build_user_imports,
    native_publication_available,
)
from .routers import (
    agents,
    asset_tags,
    bootstrap,
    configs,
    health,
    hooks,
    marketplace,
    mcp,
    permissions,
    project_editing,
    project_effects,
    project_transfers,
    projects,
    scaffold,
    settings,
    skills,
    slash_commands,
)


def custom_openapi(app: FastAPI) -> dict[str, object]:
    if app.openapi_schema:
        return app.openapi_schema
    openapi_schema = get_openapi(
        title=app.title,
        version=app.version,
        openapi_version=app.openapi_version,
        description=app.description,
        routes=app.routes,
        tags=app.openapi_tags,
        servers=app.servers,
        terms_of_service=app.terms_of_service,
        contact=app.contact,
        license_info=app.license_info,
        summary=app.summary,
    )
    # Python 3.14+ stdlib updated HTTP 422 reason phrase from "Unprocessable Entity"
    # to "Unprocessable Content" per RFC 9110. Normalize default 422 validation descriptions
    # to "Unprocessable Entity" so OpenAPI codegen is deterministic across Python 3.11-3.14+.
    for path in openapi_schema.get("paths", {}).values():
        for operation in path.values():
            if isinstance(operation, dict) and "responses" in operation:
                resp_422 = operation["responses"].get("422")
                if isinstance(resp_422, dict) and resp_422.get("description") == "Unprocessable Content":
                    resp_422["description"] = "Unprocessable Entity"
    _, future_schema = models_json_schema(
        [(model, "validation") for model in FUTURE_PROJECT_MODELS],
        ref_template="#/components/schemas/{model}",
    )
    openapi_schema["components"]["schemas"].update(future_schema.get("$defs", {}))
    app.openapi_schema = openapi_schema
    return app.openapi_schema


def _project_transfer_provider() -> Callable[[BackendContainer], ProjectTransfers | None]:
    lock = threading.Lock()
    bound_container: BackendContainer | None = None
    transfers: ProjectTransfers | None = None

    def get(container: BackendContainer) -> ProjectTransfers | None:
        nonlocal bound_container, transfers
        with lock:
            if bound_container is container:
                return transfers
            paths = container.paths
            registry = registry_path(paths.state_dir, paths.data_dir, paths.default_data_dir)
            if registry is None or not native_publication_available():
                transfers = None
            else:
                transfers = build_project_transfers(
                    container.projects, paths.data_dir.resolve(), registry.parent,
                    CanonicalUserSources(
                        container.skills_store, container.agents_store, container.slash_command_store,
                        data_directory=paths.data_dir,
                    ),
                    container.mutation_audit,
                )
            bound_container = container
            return transfers

    return get


def _project_effect_provider(
    *, imports_enabled: bool, preferences_enabled: bool,
) -> Callable[[BackendContainer], ProjectEffects | None]:
    lock = threading.Lock()
    bound_container: BackendContainer | None = None
    effects: ProjectEffects | None = None

    def get(container: BackendContainer) -> ProjectEffects | None:
        nonlocal bound_container, effects
        with lock:
            if bound_container is container:
                return effects
            paths = container.paths
            registry = registry_path(paths.state_dir, paths.data_dir, paths.default_data_dir)
            effects = None
            if registry is not None and native_publication_available():
                storage = PublicationStorage(registry.parent)
                effects = ProjectEffects(
                    storage,
                    build_user_imports(container, registry.parent) if imports_enabled else None,
                    build_preference_copies(container, storage) if preferences_enabled else None,
                )
            bound_container = container
            return effects

    return get


def create_app(
    container: BackendContainer,
    *,
    frontend_dist: Path | None = None,
    allow_remote: bool = False,
    trusted_hosts: tuple[str, ...] = (),
    api_token: str | None = None,
    enable_project_transfers: bool = False,
    enable_project_user_imports: bool = False,
    enable_project_preference_copies: bool = False,
) -> FastAPI:
    resolved_token = api_token or os.environ.get("HARNESSAM_API_TOKEN") or secrets.token_urlsafe(32)
    app = FastAPI(
        title="harness-asset-manager",
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        responses={
            400: {"model": ErrorResponse, "description": "Bad Request"},
            404: {"model": ErrorResponse, "description": "Not Found"},
            409: {"model": ErrorResponse, "description": "Conflict"},
            422: {"model": ErrorResponse, "description": "Unprocessable Entity"},
            500: {"model": ErrorResponse, "description": "Internal Server Error"},
            503: {"model": ErrorResponse, "description": "Service Unavailable"},
        },
    )
    app.openapi = lambda: custom_openapi(app)
    app.state.container = container
    app.state.container_reload_lock = threading.RLock()
    app.state.container_holder = (store_config_stamp(container), container)
    app.state.frontend_dist = frontend_dist if frontend_dist is not None and frontend_dist.exists() else None
    app.state.api_token = resolved_token
    app.state.project_write_options = ProjectWriteOptions(
        enable_project_transfers, enable_project_user_imports, enable_project_preference_copies,
    )

    app.add_middleware(
        ApiTokenMiddleware,
        api_token=resolved_token,
    )
    app.add_middleware(
        LoopbackOnlyMiddleware,
        allow_remote=allow_remote,
        trusted_hosts=trusted_hosts,
    )
    app.add_middleware(ProjectLocalOnlyMiddleware)
    install_error_handlers(app)
    app.include_router(asset_tags.router)
    app.include_router(health.router)
    app.include_router(configs.router)
    app.include_router(projects.router)
    app.include_router(project_editing.read_router)
    if enable_project_transfers or enable_project_user_imports or enable_project_preference_copies:
        app.state.project_store_lock_workers = CapacityLimiter(1)
    if enable_project_transfers:
        app.state.get_project_transfers = _project_transfer_provider()
        app.state.get_project_transfers(container)
        app.include_router(project_transfers.router)
        app.include_router(project_editing.asset_write_router)
    if enable_project_user_imports or enable_project_preference_copies:
        app.state.get_project_effects = _project_effect_provider(
            imports_enabled=enable_project_user_imports, preferences_enabled=enable_project_preference_copies,
        )
        app.state.get_project_effects(container)
        if enable_project_user_imports:
            app.include_router(project_effects.import_router)
        if enable_project_preference_copies:
            app.include_router(project_effects.preference_router)
            app.include_router(project_editing.preference_write_router)
    app.include_router(settings.router)
    app.include_router(skills.router)
    app.include_router(slash_commands.router)
    app.include_router(marketplace.router)
    app.include_router(mcp.router)
    app.include_router(hooks.router)
    app.include_router(permissions.router)
    app.include_router(scaffold.router)
    app.include_router(agents.router)
    app.include_router(bootstrap.router)

    @app.api_route(
        "/{full_path:path}",
        methods=["GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
        include_in_schema=False,
        response_model=None,
    )
    def serve_frontend(full_path: str, request: Request):
        if full_path.startswith("api/"):
            return JSONResponse(
                status_code=404,
                content={"code": "not_found", "error": f"unknown api path: /{full_path}"},
            )
        if request.method not in ("GET", "HEAD"):
            return JSONResponse(
                status_code=405,
                content={"detail": "Method Not Allowed"},
            )
        dist = app.state.frontend_dist
        if dist is None:
            return HTMLResponse("<html><body><h1>harness-asset-manager</h1><p>Frontend build missing.</p></body></html>")

        requested = (dist / full_path).resolve() if full_path else dist / "index.html"
        dist_root = dist.resolve()
        # ``is_relative_to`` — not a string prefix check: a sibling like
        # ``dist-backup/`` would pass ``startswith(str(dist_root))``.
        if full_path and requested.is_relative_to(dist_root) and requested.exists() and requested.is_file():
            return FileResponse(requested)

        index_path = dist / "index.html"
        if index_path.exists():
            return FileResponse(index_path)

        return HTMLResponse("<html><body><h1>harness-asset-manager</h1><p>Frontend index.html missing.</p></body></html>", status_code=404)

    return app
