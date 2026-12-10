"""Local-only editing endpoints for registered project assets and preferences."""

from __future__ import annotations

from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import Field, StringConstraints, model_validator

from harness_asset_manager.api.deps import StableProjectStore, get_snapshot_container
from harness_asset_manager.api.project_effects import native_publication_available
from harness_asset_manager.api.routers.project_transfers import (
    require_project_transfers,
)
from harness_asset_manager.api.schemas import ErrorResponse
from harness_asset_manager.api.schemas.projects import (
    AssetLocator,
    Digest,
    PreferenceValues,
    ProjectModel,
    ProjectScope,
    Slug,
)
from harness_asset_manager.application import BackendContainer
from harness_asset_manager.application.projects.discovery import (
    AssetFamily,
    ProjectAssetLocator,
)
from harness_asset_manager.application.projects.editing import (
    MAX_EDIT_BYTES,
    AssetEdit,
    ProjectAssetEditing,
)
from harness_asset_manager.application.projects.preference_editing import (
    ProjectPreferenceEditing,
)
from harness_asset_manager.application.projects.publication_storage import (
    PublicationStorage,
)
from harness_asset_manager.application.projects.registry import registry_path
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import ProjectHarness

_ROUTER = {
    "prefix": "/api/projects/{project_id}/edit",
    "tags": ["projects"],
    "responses": {
        403: {"model": ErrorResponse, "description": "Project access requires a local request"},
        413: {"model": ErrorResponse, "description": "Project request exceeds the size limit"},
    },
}
read_router = APIRouter(**_ROUTER)
asset_write_router = APIRouter(**_ROUTER)
preference_write_router = APIRouter(**_ROUTER)
SnapshotContainer = Annotated[BackendContainer, Depends(get_snapshot_container)]


class ProjectAssetEdit(ProjectModel):
    locator: AssetLocator
    relativePath: str
    content: str
    digest: Digest


class _SaveRequest(ProjectModel):
    expectedDigest: Digest | None = Field(description="The digest from GET, or null for an exclusive create.")
    expectedLocationRevision: Annotated[int, Field(strict=True, ge=0)] | None = Field(
        default=None, description="The registered project's locationRevision, required on creation.",
    )

    @model_validator(mode="after")
    def creation_requires_location(self) -> Self:
        if self.expectedDigest is None and self.expectedLocationRevision is None:
            raise ValueError("The project location revision is required for creation.")
        return self


class SaveProjectAsset(_SaveRequest):
    content: Annotated[str, StringConstraints(max_length=MAX_EDIT_BYTES)]


class ProjectPreferenceEdit(ProjectModel):
    values: PreferenceValues
    digest: Digest | None


class SaveProjectPreferences(_SaveRequest):
    values: PreferenceValues


def _storage(container: BackendContainer) -> PublicationStorage:
    paths = container.paths
    registry = registry_path(paths.state_dir, paths.data_dir, paths.default_data_dir)
    if registry is None or not native_publication_available():
        raise MutationError("Project writes are unavailable in this configuration.", 503, code="capability_unavailable")
    return PublicationStorage(registry.parent)


def _asset(locator: ProjectAssetLocator, edit: AssetEdit) -> ProjectAssetEdit:
    return ProjectAssetEdit(
        locator=AssetLocator(
            scope=ProjectScope(kind="project", projectId=locator.project_id),
            harness=locator.harness, family=locator.family, slug=locator.slug,
        ),
        relativePath=edit.path.as_posix(), content=edit.content, digest=edit.digest,
    )


@read_router.get("/{harness}/{family}/{slug}")
def get_project_asset_edit(
    project_id: UUID, harness: ProjectHarness, family: AssetFamily, slug: Slug, container: SnapshotContainer,
) -> ProjectAssetEdit:
    locator = ProjectAssetLocator(project_id, harness, family, slug)
    return _asset(locator, ProjectAssetEditing(container.projects).read(locator))


@asset_write_router.put("/{harness}/{family}/{slug}", dependencies=[Depends(require_project_transfers)])
def save_project_asset_edit(
    project_id: UUID, harness: ProjectHarness, family: AssetFamily, slug: Slug,
    body: SaveProjectAsset, container: StableProjectStore,
) -> ProjectAssetEdit:
    locator = ProjectAssetLocator(project_id, harness, family, slug)
    result = ProjectAssetEditing(container.projects).save(
        locator, body.content, body.expectedDigest, body.expectedLocationRevision, storage=_storage(container),
    )
    return _asset(locator, result)


@read_router.get("/claude/configs")
def get_project_preference_edit(project_id: UUID, container: SnapshotContainer) -> ProjectPreferenceEdit:
    result = ProjectPreferenceEditing(container.projects).read(project_id)
    return ProjectPreferenceEdit.model_validate({"values": result.values, "digest": result.digest})


@preference_write_router.put("/claude/configs")
def save_project_preference_edit(
    project_id: UUID, body: SaveProjectPreferences, container: StableProjectStore,
) -> ProjectPreferenceEdit:
    result = ProjectPreferenceEditing(container.projects).save(
        project_id, body.values, body.expectedDigest, body.expectedLocationRevision, storage=_storage(container),
    )
    return ProjectPreferenceEdit.model_validate({"values": result.values, "digest": result.digest})
