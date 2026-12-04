from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Response

from harness_asset_manager.api.deps import get_container
from harness_asset_manager.api.schemas import ErrorResponse
from harness_asset_manager.api.schemas.projects import (
    ProjectCreate,
    ProjectRecord,
    ProjectRegistryResponse,
    ProjectTarget,
    ProjectUpdate,
)
from harness_asset_manager.application import BackendContainer
from harness_asset_manager.application.projects.registry import Project, ProjectRegistry
from harness_asset_manager.harness.catalog import PROJECT_CAPABILITIES

router = APIRouter(
    prefix="/api/projects", tags=["projects"],
    responses={403: {"model": ErrorResponse, "description": "Project access requires a local request"}},
)


def _registry(container: BackendContainer = Depends(get_container)) -> ProjectRegistry:
    return container.projects


def _present(registry: ProjectRegistry, project: Project) -> ProjectRecord:
    return ProjectRecord(
        id=project.id,
        root=str(project.root),
        name=project.name,
        enabledHarnesses=project.enabled_harnesses,
        rootStatus=registry.status(project),
    )


@router.get("", response_model=ProjectRegistryResponse)
def list_projects(registry: ProjectRegistry = Depends(_registry)) -> ProjectRegistryResponse:
    return ProjectRegistryResponse(
        projects=[_present(registry, project) for project in registry.list()],
        targets=[
            ProjectTarget(
                harness=entry.harness, family=entry.family, pathTemplate=entry.path_template,
                preferenceKeys=entry.preference_keys,
            )
            for entry in PROJECT_CAPABILITIES
        ],
    )


@router.post(
    "", response_model=ProjectRecord, status_code=201,
    responses={200: {"model": ProjectRecord, "description": "Checkout already registered"}},
)
def register_project(
    request: ProjectCreate, response: Response, registry: ProjectRegistry = Depends(_registry),
) -> ProjectRecord:
    project, created = registry.register(request.root, request.name, request.enabledHarnesses)
    if not created:
        response.status_code = 200
    return _present(registry, project)


@router.patch("/{project_id}", response_model=ProjectRecord)
def update_project(
    project_id: UUID, request: ProjectUpdate, registry: ProjectRegistry = Depends(_registry),
) -> ProjectRecord:
    return _present(registry, registry.update(project_id, request.name, request.enabledHarnesses))


@router.delete("/{project_id}", status_code=204)
def unregister_project(project_id: UUID, registry: ProjectRegistry = Depends(_registry)) -> Response:
    registry.unregister(project_id)
    return Response(status_code=204)
