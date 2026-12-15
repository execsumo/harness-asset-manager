from __future__ import annotations

from collections import Counter
from dataclasses import replace
from pathlib import PurePosixPath
from typing import cast
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from harness_asset_manager.api.deps import (
    ProjectSnapshotContainer,
    StableProjectStore,
    get_container,
    run_project_registry_mutation,
)
from harness_asset_manager.api.project_effects import project_effects_for
from harness_asset_manager.api.routers.project_transfers import (
    optional_project_transfers,
    project_transfer_service,
)
from harness_asset_manager.api.schemas import ErrorResponse
from harness_asset_manager.api.schemas.projects import (
    AssetLocator,
    ConfirmedProjectEffect,
    PreferenceValues,
    ProjectAsset,
    ProjectAssetChangesSetting,
    ProjectAssetsInventory,
    ProjectCreate,
    ProjectInventoryIssue,
    ProjectObservedAsset,
    ProjectObservedInventory,
    ProjectObservedTarget,
    ProjectPreferencesInventory,
    ProjectRecord,
    ProjectRecovery,
    ProjectRecoveryTransaction,
    ProjectRegistryResponse,
    ProjectRelink,
    ProjectScope,
    ProjectTarget,
    ProjectUpdate,
    ProjectUserImportsSetting,
    ProjectWriteCapability,
    ProjectWriteSettings,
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
from harness_asset_manager.application.projects.observed import read_observed_config
from harness_asset_manager.application.projects.preferences import (
    read_project_preferences,
)
from harness_asset_manager.application.projects.publication_storage import (
    PublicationStorage,
)
from harness_asset_manager.application.projects.recovery import known_project_targets
from harness_asset_manager.application.projects.registry import (
    Project,
    ProjectRegistry,
    registry_path,
)
from harness_asset_manager.application.projects.write_settings import (
    ProjectWriteOptions,
    read_project_write_settings,
    update_project_write_settings,
)
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import (
    PROJECT_CAPABILITIES,
    PROJECT_OBSERVED_CAPABILITIES,
    ProjectFamily,
    ProjectHarness,
    ProjectObservedFamily,
)
from harness_asset_manager.runtime.state import record_live_project_writes

_MAX_LOCKFILE_BYTES = 1024 * 1024
_RETAIN_FILES = "Preserve the live files and the retained transaction directory for manual review."
_REVIEW_UNAVAILABLE = "The transaction intent or its targets could not be verified. " + _RETAIN_FILES
_REVIEW_PARTIAL = "Some writes are still staged. Compare the live and staged files before making any manual change."
_REVIEW_CHANGED = "The live or retained files no longer match the publication journal. " + _RETAIN_FILES

router = APIRouter(
    prefix="/api/projects", tags=["projects"],
    responses={403: {"model": ErrorResponse, "description": "Project access requires a local request"}},
)


def _registry(container: BackendContainer = Depends(get_container)) -> ProjectRegistry:
    return container.projects


def _present(registry: ProjectRegistry, project: Project) -> ProjectRecord:
    status, candidate = registry.inspect_status(project)
    return ProjectRecord(
        id=project.id,
        root=str(project.root),
        name=project.name,
        enabledHarnesses=project.enabled_harnesses,
        rootStatus=status,
        deviceChangeReview=registry.device_change_review(project, candidate) if candidate is not None else None,
        locationRevision=project.location_revision,
    )


@router.get("/write-settings", response_model=ProjectWriteSettings)
def project_write_settings(request: Request, container: ProjectSnapshotContainer) -> ProjectWriteSettings:
    return _project_write_settings(request, container, read_project_write_settings(container.paths))


@router.put("/write-settings/user-imports", response_model=ProjectWriteSettings)
def set_project_user_imports(
    request: Request, change: ProjectUserImportsSetting, container: StableProjectStore,
) -> ProjectWriteSettings:
    effects = project_effects_for(request, container)
    imports = effects.imports if effects else None
    if change.enabled and imports is None:
        raise MutationError("Project-to-User imports are unavailable in this configuration.", 503, code="capability_unavailable")
    configured = update_project_write_settings(container.paths, {"enable_project_user_imports": change.enabled})
    active = cast(ProjectWriteOptions, request.app.state.project_write_options)
    if not change.enabled and imports is not None:
        imports.clear_previews()
    # The stable project store lock also covers import preview and apply.
    next_active = replace(active, enable_project_user_imports=change.enabled)
    record_live_project_writes(container.paths, next_active)
    request.app.state.project_write_options = next_active
    return _project_write_settings(request, container, configured)


@router.put("/write-settings/asset-changes", response_model=ProjectWriteSettings)
def set_project_asset_changes(
    request: Request, change: ProjectAssetChangesSetting, container: StableProjectStore,
) -> ProjectWriteSettings:
    transfers = project_transfer_service(request, container)
    if change.enabled and transfers is None:
        raise MutationError("Project asset changes are unavailable in this configuration.", 503, code="capability_unavailable")
    configured = update_project_write_settings(container.paths, {"enable_project_transfers": change.enabled})
    active = cast(ProjectWriteOptions, request.app.state.project_write_options)
    if not change.enabled and transfers is not None:
        transfers.clear_reviews()
    # Serialize with transfer and project asset writes via StableProjectStore.
    next_active = replace(active, enable_project_transfers=change.enabled)
    record_live_project_writes(container.paths, next_active)
    request.app.state.project_write_options = next_active
    return _project_write_settings(request, container, configured)


def _project_write_settings(
    request: Request, container: BackendContainer, configured: ProjectWriteOptions,
) -> ProjectWriteSettings:
    active = cast(ProjectWriteOptions, request.app.state.project_write_options)
    effects = project_effects_for(request, container)
    imports_supported = effects is not None and effects.imports is not None
    transfers_supported = project_transfer_service(request, container) is not None
    return ProjectWriteSettings(
        transfers=_write_capability(
            configured.enable_project_transfers, active.enable_project_transfers,
            active.enable_project_transfers and transfers_supported,
        ) if transfers_supported else ProjectWriteCapability(
            configured=configured.enable_project_transfers, available=False, reason="unavailable",
        ),
        userImports=_write_capability(
            configured.enable_project_user_imports, active.enable_project_user_imports,
            active.enable_project_user_imports and imports_supported,
        ) if imports_supported else ProjectWriteCapability(
            configured=configured.enable_project_user_imports, available=False, reason="unavailable",
        ),
        preferenceCopies=_write_capability(
            configured.enable_project_preference_copies, active.enable_project_preference_copies,
            effects is not None and effects.preferences is not None,
        ),
    )


def _write_capability(configured: bool, enabled: bool, available: bool) -> ProjectWriteCapability:
    if enabled and not available:
        return ProjectWriteCapability(configured=configured, available=False, reason="unavailable")
    if configured != enabled:
        return ProjectWriteCapability(configured=configured, available=available, reason="restart_required")
    return ProjectWriteCapability(configured=configured, available=available, reason="available" if available else "disabled")


def _publication_storage(container: BackendContainer) -> PublicationStorage:
    paths = container.paths
    registry = registry_path(paths.state_dir, paths.data_dir, paths.default_data_dir)
    if registry is None:
        raise MutationError("Device-local project publication storage is unavailable.", 503)
    return PublicationStorage(registry.parent)


@router.get("", response_model=ProjectRegistryResponse)
def list_projects(request: Request, container: ProjectSnapshotContainer) -> ProjectRegistryResponse:
    registry = container.projects
    effects = project_effects_for(request, container)
    active = cast(ProjectWriteOptions, request.app.state.project_write_options)
    return ProjectRegistryResponse(
        projects=[_present(registry, project) for project in registry.list()],
        targets=[
            ProjectTarget(
                harness=entry.harness, family=entry.family, pathTemplate=entry.path_template,
                preferenceKeys=entry.preference_keys,
            )
            for entry in PROJECT_CAPABILITIES
        ],
        observedTargets=[
            ProjectObservedTarget(harness=entry.harness, family=entry.family, pathTemplate=entry.relative_path)
            for entry in PROJECT_OBSERVED_CAPABILITIES
        ],
        transferWritesAvailable=optional_project_transfers(request, container) is not None,
        userImportWritesAvailable=active.enable_project_user_imports and effects is not None and effects.imports is not None,
        preferenceCopyWritesAvailable=effects is not None and effects.preferences is not None,
    )


@router.post(
    "", response_model=ProjectRecord, status_code=201,
    responses={200: {"model": ProjectRecord, "description": "Checkout already registered"}},
)
async def register_project(
    request: Request, body: ProjectCreate, response: Response, registry: ProjectRegistry = Depends(_registry),
) -> ProjectRecord:
    def register() -> tuple[ProjectRecord, bool]:
        project, created = registry.register(body.root, body.name, body.enabledHarnesses)
        return _present(registry, project), created

    record, created = await run_project_registry_mutation(request, register)
    if not created:
        response.status_code = 200
    return record


@router.patch("/{project_id}", response_model=ProjectRecord)
async def update_project(
    project_id: UUID, request: Request, body: ProjectUpdate, registry: ProjectRegistry = Depends(_registry),
) -> ProjectRecord:
    return await run_project_registry_mutation(
        request, lambda: _present(registry, registry.update(project_id, body.name, body.enabledHarnesses)),
    )


@router.post("/{project_id}/relink", response_model=ProjectRecord)
async def relink_project(
    project_id: UUID, request: Request, body: ProjectRelink, registry: ProjectRegistry = Depends(_registry),
) -> ProjectRecord:
    return await run_project_registry_mutation(
        request, lambda: _present(registry, registry.relink(project_id, body.root, device_change_review=body.deviceChangeReview)),
    )


@router.get("/{project_id}/recovery", response_model=ProjectRecovery)
def project_recovery(project_id: UUID, container: ProjectSnapshotContainer) -> ProjectRecovery:
    registry = container.projects
    project = registry.get(project_id)
    status, candidate = registry.inspect_status(project)
    if candidate is not None:
        try:
            pending = _publication_storage(container).pending(project.id, project.root, candidate.root)
        except (OSError, ValueError, MutationError):
            return ProjectRecovery(transactions=[], guidance="Recovery storage could not be inspected safely. " + _RETAIN_FILES)
        if not pending:
            return ProjectRecovery(transactions=[], guidance="Verify the checkout to keep the current registration.")
        return ProjectRecovery(transactions=[
            ProjectRecoveryTransaction(
                transactionId=transaction_id, purpose="unknown", status="manual", relativePaths=[],
                retainedPath=f"project-publication/{project.id.hex}/{transaction_id.hex}",
                guidance="The filesystem ID changed. " + _RETAIN_FILES,
            )
            for transaction_id in pending
        ], guidance="Review the retained transactions before verifying this checkout.")
    if status != "available":
        return ProjectRecovery(transactions=[], guidance="Relink the original checkout to review any retained transactions.")
    try:
        storage = _publication_storage(container)
        with (
            registry.open_registered_checkout(project),
            storage.existing_project_journal(project.id, project.root, project.identity.root) as journal,
        ):
            transactions: list[ProjectRecoveryTransaction] = []
            for transaction_id in journal.pending():
                retained_path = f"project-publication/{project.id.hex}/{transaction_id.hex}"
                try:
                    review = journal.review_published(transaction_id, known_targets=known_project_targets)
                except MutationError:
                    transactions.append(ProjectRecoveryTransaction(
                        transactionId=transaction_id, purpose="unknown", status="manual",
                        relativePaths=[], retainedPath=retained_path, guidance=_REVIEW_UNAVAILABLE,
                    ))
                    continue
                if review.state == "complete":
                    continue
                purpose = review.purpose
                assert purpose in ("asset_transfer", "copy_preferences", "project_asset_edit")
                transactions.append(ProjectRecoveryTransaction(
                    transactionId=transaction_id, purpose=purpose,
                    status="confirmable" if review.state == "published" else "manual",
                    relativePaths=[path.as_posix() for path in review.paths],
                    retainedPath=retained_path,
                    guidance={
                        "published": "Confirm the published transaction to clear the recovery block. Backups are retained.",
                        "partial": _REVIEW_PARTIAL, "changed": _REVIEW_CHANGED,
                    }[review.state],
                ))
    except FileNotFoundError:
        return ProjectRecovery(transactions=[])
    except (OSError, MutationError):
        return ProjectRecovery(
            transactions=[], guidance="Recovery storage could not be inspected safely. " + _RETAIN_FILES,
        )
    return ProjectRecovery(transactions=transactions)


@router.post("/{project_id}/recovery/{transaction_id}/confirm", status_code=204)
def confirm_project_recovery(
    project_id: UUID, transaction_id: UUID, request: ConfirmedProjectEffect,
    container: StableProjectStore,
) -> Response:
    registry = container.projects
    project = registry.get(project_id)
    try:
        storage = _publication_storage(container)
        with (
            registry.open_registered_checkout(project),
            storage.existing_project_journal(project.id, project.root, project.identity.root) as journal,
        ):
            review = journal.review_published(transaction_id, known_targets=known_project_targets, confirm=True)
    except (OSError, MutationError):
        raise MutationError(_REVIEW_UNAVAILABLE, 409, code="recovery_required") from None
    if review.state in {"partial", "changed"}:
        guidance = _REVIEW_PARTIAL if review.state == "partial" else _REVIEW_CHANGED
        raise MutationError(guidance, 409, code="recovery_required")
    return Response(status_code=204)


@router.delete("/{project_id}", status_code=204)
async def unregister_project(
    project_id: UUID, request: Request, registry: ProjectRegistry = Depends(_registry),
) -> Response:
    await run_project_registry_mutation(request, lambda: registry.unregister(project_id))
    return Response(status_code=204)


def _inventory_recovery_required(container: BackendContainer, project: Project) -> bool:
    try:
        storage = _publication_storage(container)
        return bool(storage.pending(project.id, project.root, project.identity.root))
    except (OSError, MutationError):
        return True


def _observed_inventory(
    container: BackendContainer, scope: ProjectScope, harness: ProjectHarness, family: ProjectObservedFamily,
) -> ProjectObservedInventory:
    registry = container.projects
    project = registry.get(scope.projectId)
    targets = [entry for entry in PROJECT_OBSERVED_CAPABILITIES if (entry.harness, entry.family) == (harness, family)]
    if not targets:
        raise MutationError("That harness and family have no project target.", 422)
    if harness not in project.enabled_harnesses:
        raise MutationError("That harness is disabled for this project.", 422)
    items: dict[str, ProjectObservedAsset] = {}
    counts: Counter[str] = Counter()
    issues: list[ProjectInventoryIssue] = []
    with registry.open_registered_checkout(project) as root_fd:
        recovery_required = _inventory_recovery_required(container, project)
        specs = container.hooks_store.list_managed() if family == "hooks" else ()
        for target in targets:
            result = read_observed_config(root_fd, target, specs)
            if result.issue is not None:
                issues.append(ProjectInventoryIssue(relativePath=target.relative_path, reason=result.issue))
            for item in result.items:
                if item.id in items:
                    continue
                name = item.name
                # Number safe fallback labels across both Codex sources, after deduplicating identities.
                if item.numbered:
                    counts[name] += 1
                    name = f"{name} · {counts[name]}"
                items[item.id] = ProjectObservedAsset(id=item.id, name=name, relativePath=target.relative_path)
    return ProjectObservedInventory(
        scope=scope, harness=harness, family=family, items=[items[key] for key in sorted(items)],
        recoveryRequired=recovery_required, issues=issues,
    )


@router.get(
    "/{project_id}/inventory/{harness}/{family}",
    response_model=ProjectAssetsInventory | ProjectPreferencesInventory | ProjectObservedInventory,
)
def project_inventory(
    project_id: UUID, harness: ProjectHarness, family: ProjectFamily | ProjectObservedFamily, request: Request,
    container: ProjectSnapshotContainer,
) -> ProjectAssetsInventory | ProjectPreferencesInventory | ProjectObservedInventory:
    registry = container.projects
    scope = ProjectScope(kind="project", projectId=project_id)
    if family in ("mcp", "hooks"):
        return _observed_inventory(container, scope, harness, family)
    transfers = optional_project_transfers(request, container)
    project = registry.get(project_id)
    with registry.open_checkout(project_id, harness, family):
        recovery_required = _inventory_recovery_required(container, project)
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
                description=item.description,
                resyncAvailable=(
                    transfers is not None and not recovery_required and item.pin is not None
                    and item.local_status in {"missing", "modified"} and transfers.cached_revision(item.pin.installed_digest)
                ),
            )
            for item in result.items
        ],
    )
