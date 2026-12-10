"""Explicitly confirmed Project to User imports and allowlisted preference copies."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request

from harness_asset_manager.api.deps import StableProjectStore, get_container
from harness_asset_manager.api.project_effects import (
    ProjectEffects,
    project_effects_for,
    require_preference_journals_ready,
)
from harness_asset_manager.api.routers.project_transfers import _changes, _diff_text
from harness_asset_manager.api.schemas import ErrorResponse
from harness_asset_manager.api.schemas.projects import (
    AffectedTarget,
    ApplyResult,
    AssetLocator,
    AssetPreview,
    PreferenceApplyRequest,
    PreferenceChange,
    PreferenceLocator,
    PreferencePreview,
    PreferencePreviewRequest,
    RevisionPin,
    UserImportApplyRequest,
    UserImportPreviewRequest,
)
from harness_asset_manager.application import BackendContainer
from harness_asset_manager.application.projects.discovery import ProjectAssetLocator
from harness_asset_manager.application.projects.preferences import (
    PreferenceLocator as ServicePreferenceLocator,
)
from harness_asset_manager.application.projects.preferences import (
    ProjectPreferencesService,
)
from harness_asset_manager.application.projects.publication_storage import (
    PublicationStorage,
)
from harness_asset_manager.application.projects.transfers import UserAsset
from harness_asset_manager.application.projects.user_imports import ProjectUserImports
from harness_asset_manager.errors import MutationError

_LOCAL_ERRORS: dict[int | str, dict[str, object]] = {
    403: {"model": ErrorResponse, "description": "Project access requires a local request"},
    413: {"model": ErrorResponse, "description": "Project request exceeds the size limit"},
}
import_router = APIRouter(
    prefix="/api/projects/{project_id}/import-to-user", tags=["projects"], responses=_LOCAL_ERRORS,
)
preference_router = APIRouter(
    prefix="/api/projects/{project_id}/copy-preferences", tags=["projects"], responses=_LOCAL_ERRORS,
)

Container = Annotated[BackendContainer, Depends(get_container)]


def _effects(request: Request, container: StableProjectStore) -> ProjectEffects:
    services = project_effects_for(request, container)
    if services is None:
        raise MutationError("Project writes are unavailable in this configuration.", 503, code="capability_unavailable")
    return services


Effects = Annotated[ProjectEffects, Depends(_effects)]


def _imports(request: Request, container: StableProjectStore) -> ProjectUserImports:
    if not request.app.state.project_write_options.enable_project_user_imports:
        raise MutationError("Project-to-User imports are turned off in Settings.", 404, code="capability_disabled")
    effects = project_effects_for(request, container)
    if effects is None or effects.imports is None:
        raise MutationError("Project-to-User imports are unavailable in this configuration.", 503, code="capability_unavailable")
    return effects.imports


def _preferences(effects: Effects) -> ProjectPreferencesService:
    if effects.preferences is None:
        raise MutationError("Project preference copies are unavailable in this configuration.", 503, code="capability_unavailable")
    return effects.preferences


def _storage(effects: Effects) -> PublicationStorage:
    return effects.storage


Imports = Annotated[ProjectUserImports, Depends(_imports)]
Preferences = Annotated[ProjectPreferencesService, Depends(_preferences)]
Storage = Annotated[PublicationStorage, Depends(_storage)]


def _import_pair(
    project_id: UUID, source: AssetLocator, destination: AssetLocator,
) -> tuple[ProjectAssetLocator, UserAsset]:
    if source.scope.kind != "project" or source.scope.projectId != project_id:
        raise MutationError("The import source must belong to the project in the request path.", 422)
    if destination.scope.kind != "user" or (source.harness, source.family) != (destination.harness, destination.family):
        raise MutationError("Select a User destination with the same harness and family as the source.", 422)
    return (
        ProjectAssetLocator(project_id, source.harness, source.family, source.slug),
        UserAsset(destination.family, destination.slug),
    )


def _import_ready(container: BackendContainer, storage: PublicationStorage, source: ProjectAssetLocator) -> None:
    project = container.projects.get(source.project_id)
    with container.projects.open_checkout(source.project_id, source.harness, source.family):
        if storage.pending(project.id, project.root, project.identity.root):
            raise MutationError("The source checkout has an interrupted publication.", 409, code="recovery_required")


@import_router.post("/preview", response_model=AssetPreview)
def preview_user_import(
    project_id: UUID, request: UserImportPreviewRequest, imports: Imports, container: Container, storage: Storage,
) -> AssetPreview:
    source, destination = _import_pair(project_id, request.source, request.destination)
    _import_ready(container, storage, source)
    preview = imports.preview(source, destination, revision=request.revision)
    receipt = preview.receipt
    changes = _changes(preview.changes)
    expires = datetime.now(UTC) + timedelta(seconds=preview.expires_at_monotonic - monotonic())
    return AssetPreview(
        operation="import_to_user", token=str(preview.token), expiresAt=expires.isoformat(),
        destination=request.destination, destinationPath=str(preview.destination_path), effect="create",
        diff=_diff_text(changes), fileChanges=changes, rendererVersion=receipt.renderer_version,
        pin=RevisionPin(
            sourceId=receipt.source_id, revision=receipt.source_revision, installedDigest=receipt.canonical_digest,
        ),
    )


@import_router.post("/apply", response_model=ApplyResult)
def apply_user_import(
    project_id: UUID, request: UserImportApplyRequest, imports: Imports, container: Container, storage: Storage,
) -> ApplyResult:
    source, destination = _import_pair(project_id, request.source, request.destination)
    _import_ready(container, storage, source)
    result = imports.apply(destination, request.token, source=source)
    if destination.family == "skills":
        container.skills_read_models.invalidate()
    return ApplyResult(affected=[
        AffectedTarget(locator=request.destination, resultingDigest=result.receipt.canonical_digest),
    ])


def _preference_pair(
    project_id: UUID, source: PreferenceLocator, destination: PreferenceLocator,
) -> tuple[ServicePreferenceLocator, ServicePreferenceLocator]:
    source_id = source.scope.projectId if source.scope.kind == "project" else None
    destination_id = destination.scope.projectId if destination.scope.kind == "project" else None
    if project_id != (destination_id or source_id) or source_id == destination_id:
        raise MutationError("Select distinct settings scopes and use the destination project when present.", 422)
    if set(source.keys) != set(destination.keys):
        raise MutationError("Select the same preference keys at both endpoints.", 422)
    return ServicePreferenceLocator(source_id, source.keys), ServicePreferenceLocator(destination_id, destination.keys)


@preference_router.post("/preview", response_model=PreferencePreview)
def preview_preference_copy(
    project_id: UUID, request: PreferencePreviewRequest, preferences: Preferences, container: Container, storage: Storage,
) -> PreferencePreview:
    source, destination = _preference_pair(project_id, request.source, request.destination)
    require_preference_journals_ready(container, storage, (source.project_id, destination.project_id))
    preview = preferences.preview(project_id, source, destination)
    return PreferencePreview(
        operation="copy_preferences", token=preview.token, expiresAt=preview.expires_at.isoformat(),
        destination=request.destination, destinationPath=str(preview.destination_path), effect=preview.effect,
        changes=[PreferenceChange(key=change.key, before=change.before, after=change.after) for change in preview.changes],
    )


@preference_router.post("/apply", response_model=ApplyResult)
def apply_preference_copy(
    project_id: UUID, request: PreferenceApplyRequest, preferences: Preferences, container: Container, storage: Storage,
) -> ApplyResult:
    source, destination = _preference_pair(project_id, request.source, request.destination)
    require_preference_journals_ready(container, storage, (source.project_id, destination.project_id))
    result = preferences.apply(project_id, request.token, endpoints=(source, destination))
    return ApplyResult(affected=[
        AffectedTarget(locator=request.destination, resultingDigest=result.resulting_digest),
    ] if result.changed else [])
