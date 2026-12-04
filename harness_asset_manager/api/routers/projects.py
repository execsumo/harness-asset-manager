from __future__ import annotations

from pathlib import PurePosixPath
from typing import cast
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from harness_asset_manager.api.deps import get_container
from harness_asset_manager.api.project_effects import project_effects_for
from harness_asset_manager.api.routers.project_transfers import (
    optional_project_transfers,
)
from harness_asset_manager.api.schemas import ErrorResponse
from harness_asset_manager.api.schemas.projects import (
    AssetLocator,
    PreferenceValues,
    ProjectAsset,
    ProjectAssetsInventory,
    ProjectCreate,
    ProjectInventoryIssue,
    ProjectPreferencesInventory,
    ProjectRecord,
    ProjectRegistryResponse,
    ProjectScope,
    ProjectTarget,
    ProjectUpdate,
    RevisionPin,
)
from harness_asset_manager.application import BackendContainer
from harness_asset_manager.application.projects.contracts import probe_file
from harness_asset_manager.application.projects.discovery import (
    AssetPin,
    ProjectAssetDiscovery,
)
from harness_asset_manager.application.projects.lockfile import (
    LOCKFILE_NAME,
    LockfileError,
    decode_lockfile,
)
from harness_asset_manager.application.projects.preferences import (
    read_project_preferences,
)
from harness_asset_manager.application.projects.registry import Project, ProjectRegistry
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import (
    PROJECT_CAPABILITIES,
    ProjectFamily,
    ProjectHarness,
)

_MAX_LOCKFILE_BYTES = 1024 * 1024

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
def list_projects(request: Request, registry: ProjectRegistry = Depends(_registry)) -> ProjectRegistryResponse:
    effects = project_effects_for(request)
    return ProjectRegistryResponse(
        projects=[_present(registry, project) for project in registry.list()],
        targets=[
            ProjectTarget(
                harness=entry.harness, family=entry.family, pathTemplate=entry.path_template,
                preferenceKeys=entry.preference_keys,
            )
            for entry in PROJECT_CAPABILITIES
        ],
        transferWritesAvailable=optional_project_transfers(request) is not None,
        userImportWritesAvailable=effects is not None and effects.imports is not None,
        preferenceCopyWritesAvailable=effects is not None and effects.preferences is not None,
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


@router.get(
    "/{project_id}/inventory/{harness}/{family}",
    response_model=ProjectAssetsInventory | ProjectPreferencesInventory,
)
def project_inventory(
    project_id: UUID, harness: ProjectHarness, family: ProjectFamily, request: Request,
    registry: ProjectRegistry = Depends(_registry),
) -> ProjectAssetsInventory | ProjectPreferencesInventory:
    scope = ProjectScope(kind="project", projectId=project_id)
    transfers = optional_project_transfers(request)
    recovery_required = False
    if transfers is not None:
        try:
            recovery_required = bool(transfers.pending_in_checkout(project_id, harness, family))
        except MutationError as error:
            if error.code != "recovery_required":
                raise
            recovery_required = True
    effects = project_effects_for(request) if transfers is None else None
    if effects is not None:
        project = registry.get(project_id)
        with registry.open_checkout(project_id, harness, family):
            try:
                recovery_required = bool(effects.storage.pending(project_id, project.root, project.identity.root))
            except MutationError as error:
                if error.code != "recovery_required":
                    raise
                recovery_required = True
    if family == "configs":
        if harness != "claude":
            raise MutationError("That harness and family have no project target.", 422)
        values = read_project_preferences(registry, project_id)
        return ProjectPreferencesInventory(
            scope=scope, harness=harness, family=family,
            values=cast(PreferenceValues, values), recoveryRequired=recovery_required,
        )

    pins: dict[str, AssetPin] = {}
    issues: list[ProjectInventoryIssue] = []
    lockfile_path = PurePosixPath(LOCKFILE_NAME)
    with registry.open_checkout(project_id, harness, family) as root_fd:
        lockfile = probe_file(root_fd, lockfile_path, max_bytes=_MAX_LOCKFILE_BYTES)
        if lockfile is not None:
            try:
                pins = {
                    pin.slug: AssetPin(pin.source_id, pin.revision, pin.installed_digest)
                    for pin in decode_lockfile(lockfile.content)
                    if (pin.harness, pin.family) == (harness, family)
                }
            except LockfileError:
                issues.append(ProjectInventoryIssue(
                    relativePath=LOCKFILE_NAME,
                    reason="Pin status is unavailable because the lockfile is invalid or unsupported.",
                ))
        result = ProjectAssetDiscovery(registry).scan(project_id, harness, family, pins=pins)
        current = probe_file(root_fd, lockfile_path, max_bytes=_MAX_LOCKFILE_BYTES)
        if (current.stamp if current else None) != (lockfile.stamp if lockfile else None):
            raise MutationError("The project lockfile changed during discovery.", 409)

    issues.extend(ProjectInventoryIssue(relativePath=issue.relative_path, reason=issue.reason) for issue in result.issues)
    source_mappings = transfers.observe_origin_mappings(pin.source_id for pin in pins.values()) if transfers else {}
    return ProjectAssetsInventory(
        scope=scope, harness=harness, family=family, recoveryRequired=recovery_required, issues=issues,
        items=[
            ProjectAsset(
                locator=AssetLocator(scope=scope, harness=harness, family=family, slug=item.locator.slug),
                relativePath=item.relative_path,
                pin=RevisionPin(
                    sourceId=item.pin.source_id, revision=item.pin.revision, installedDigest=item.pin.installed_digest,
                ) if item.pin else None,
                localStatus=item.local_status, sourceStatus=item.source.status,
                sourceMapped=source_mappings.get(item.pin.source_id) if item.pin else None,
                availableRevision=item.source.available_revision, reason=item.reason,
                resyncAvailable=(
                    transfers is not None and not recovery_required and item.pin is not None
                    and item.local_status in {"missing", "modified"} and transfers.cached_revision(item.pin.installed_digest)
                ),
            )
            for item in result.items
        ],
    )
