from __future__ import annotations

from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Annotated, Callable, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from harness_asset_manager.api.deps import (
    ProjectSnapshotContainer,
    StableProjectStore,
    get_container,
)
from harness_asset_manager.api.schemas import ErrorResponse
from harness_asset_manager.api.schemas.projects import (
    AffectedTarget,
    ApplyRequest,
    ApplyResult,
    AssetCollision,
    AssetLocator,
    AssetPreview,
    CaptureRevisionRequest,
    CaptureRevisionResult,
    CheckUpdatesRequest,
    CheckUpdatesResult,
    ProjectFileChange,
    ProjectFileVersion,
    ProjectScope,
    ProjectTransferPreviewRequest,
    ReconnectSourceRequest,
    ReconnectSourceResult,
    RevisionPin,
    UserScope,
)
from harness_asset_manager.application import BackendContainer
from harness_asset_manager.application.projects.discovery import (
    AssetFamily,
    ProjectAssetLocator,
)
from harness_asset_manager.application.projects.lockfile import InstallPin
from harness_asset_manager.application.projects.transfers import (
    FileChange,
    FileVersion,
    ProjectTransfers,
    Source,
    UserAsset,
)
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import ProjectHarness


def project_transfer_service(request: Request, container: BackendContainer) -> ProjectTransfers | None:
    get_transfers = cast(Callable[[BackendContainer], ProjectTransfers | None], request.app.state.get_project_transfers)
    return get_transfers(container)


def project_asset_changes_enabled(request: Request) -> bool:
    return request.app.state.project_write_options.enable_project_transfers is True


def optional_project_transfers(request: Request, container: BackendContainer) -> ProjectTransfers | None:
    return project_transfer_service(request, container) if project_asset_changes_enabled(request) else None


def require_project_transfers(request: Request, container: StableProjectStore) -> ProjectTransfers:
    if not project_asset_changes_enabled(request):
        raise MutationError("Project asset changes are turned off in Settings.", 404, code="capability_disabled")
    transfers = project_transfer_service(request, container)
    if transfers is None:
        raise MutationError("Project asset changes are unavailable in this configuration.", 503, code="capability_unavailable")
    return transfers


Transfers = Annotated[ProjectTransfers, Depends(require_project_transfers)]


router = APIRouter(
    prefix="/api/projects/{project_id}", tags=["projects"],
    responses={403: {"model": ErrorResponse, "description": "Project access requires a local request"}},
)


def _destination(project_id: UUID, locator: AssetLocator) -> ProjectAssetLocator:
    if locator.scope.kind != "project" or locator.scope.projectId != project_id:
        raise MutationError("The target must belong to the project in the request path.", 422)
    return ProjectAssetLocator(project_id, locator.harness, locator.family, locator.slug)


def _source(locator: AssetLocator) -> Source:
    if locator.scope.kind == "user":
        if locator.harness == "codex" and locator.family != "skills":
            raise MutationError("That harness and family have no transfer source.", 422)
        return UserAsset(locator.family, locator.slug)
    return _destination(locator.scope.projectId, locator)


def _locator(destination: ProjectAssetLocator) -> AssetLocator:
    return AssetLocator(
        scope=ProjectScope(kind="project", projectId=destination.project_id),
        harness=destination.harness, family=destination.family, slug=destination.slug,
    )


def _require_ready(transfers: ProjectTransfers, target: ProjectAssetLocator) -> None:
    if transfers.pending(target):
        raise MutationError("The checkout has an interrupted publication.", 409, code="recovery_required")


def _pin(pin: InstallPin) -> RevisionPin:
    return RevisionPin(sourceId=pin.source_id, revision=pin.revision, installedDigest=pin.installed_digest)


def _version(version: FileVersion | None) -> ProjectFileVersion | None:
    if version is None:
        return None
    return ProjectFileVersion(digest=version.digest, size=version.size, executable=version.executable)


def _changes(changes: tuple[FileChange, ...]) -> list[ProjectFileChange]:
    return [
        ProjectFileChange(path=change.path.as_posix(), before=_version(change.before), after=_version(change.after))
        for change in changes
    ]


def _diff_text(changes: list[ProjectFileChange], *, text_diffs: dict[str, str] | None = None) -> str:
    def describe(version: ProjectFileVersion | None) -> str:
        if version is None:
            return "absent"
        mode = "100755" if version.executable else "100644"
        return f"{mode} {version.digest} ({version.size} bytes)"

    blocks = []
    for row in changes:
        block = f"{row.path}\n- {describe(row.before)}\n+ {describe(row.after)}"
        if text_diffs and row.path in text_diffs:
            block += "\n" + text_diffs[row.path]
        blocks.append(block)
    return "\n".join(blocks)


@router.get("/user-sources/{harness}/{family}", response_model=list[AssetLocator])
def user_sources(
    project_id: UUID, harness: ProjectHarness, family: AssetFamily, request: Request, container: ProjectSnapshotContainer,
) -> list[AssetLocator]:
    if not project_asset_changes_enabled(request):
        raise MutationError("Project asset changes are turned off in Settings.", 404, code="capability_disabled")
    transfers = project_transfer_service(request, container)
    if transfers is None:
        raise MutationError("Project asset changes are unavailable in this configuration.", 503, code="capability_unavailable")
    scope = UserScope(kind="user")
    return [
        AssetLocator(scope=scope, harness=harness, family=family, slug=source.slug)
        for source in transfers.list_user_sources(project_id, harness, family)
    ]


@router.post("/capture", response_model=CaptureRevisionResult)
def capture(
    project_id: UUID, request: CaptureRevisionRequest, transfers: Transfers,
    container: Annotated[BackendContainer, Depends(get_container)],
) -> CaptureRevisionResult:
    source = _source(request.source)
    if isinstance(source, ProjectAssetLocator):
        _destination(project_id, request.source)
        _require_ready(transfers, source)
        selected = transfers.capture(source, save_as_origin=request.saveAsOrigin)
    else:
        if request.saveAsOrigin:
            raise MutationError("Saving as a new origin requires a project asset.", 422)
        anchor = container.projects.get(project_id)
        selected = transfers.capture(source, user_harness=request.source.harness, anchor=anchor)
    return CaptureRevisionResult(sourceId=selected.source_id, revision=selected.revision, selectionToken=selected.token)


@router.post(
    "/preview", response_model=AssetPreview,
    responses={409: {"model": AssetCollision | ErrorResponse, "description": "Transfer conflict"}},
)
def preview(project_id: UUID, request: ProjectTransferPreviewRequest, transfers: Transfers) -> AssetPreview | JSONResponse:
    destination = _destination(project_id, request.destination)
    operation = request.operation
    _require_ready(transfers, destination)

    if operation == "resync":
        if request.source is not None or request.selectionToken is not None or request.linkExisting:
            raise MutationError("Resync uses the destination's existing pin.", 422)
        reviewed = transfers.preview_resync(destination, revision=request.revision)
    else:
        if request.selectionToken is None or request.revision is None:
            raise MutationError("A captured revision selection is required.", 422)
        if operation == "install" and request.source is None:
            raise MutationError("Install requires a source locator.", 422)
        if operation == "update" and request.linkExisting:
            raise MutationError("Linking is only available for install.", 422)
        source = _source(request.source) if request.source else None
        transfers.verify_selection_request(
            request.selectionToken, request.revision, source,
            user_harness=request.source.harness if request.source else None,
        )
        if operation == "install":
            reviewed = transfers.preview_install(destination, request.selectionToken, link_existing=request.linkExisting)
        else:
            # A drifted destination can be reviewed. The service requires a
            # separate affirmative confirmation before consuming a replacement token.
            reviewed = transfers.preview_update(destination, request.selectionToken, replace_local=True)

    changes = _changes(reviewed.changes)
    path = reviewed.path.as_posix()
    diff = _diff_text(changes, text_diffs={
        change.path.as_posix(): change.text_diff for change in reviewed.changes if change.text_diff
    })
    if reviewed.token is None:
        collision = AssetCollision(
            error="The destination is occupied or already pinned.", destination=request.destination,
            destinationPath=path, diff=diff, fileChanges=changes,
        )
        return JSONResponse(collision.model_dump(mode="json"), status_code=409)

    effect: Literal["create", "replace", "link", "no_change"]
    if reviewed.effect == "no_change":
        effect = "no_change"
    elif reviewed.effect == "link_existing":
        effect = "link"
    else:
        effect = "replace" if reviewed.replaces_existing else "create"
    assert reviewed.expires_at_monotonic is not None
    expires = datetime.now(UTC) + timedelta(seconds=reviewed.expires_at_monotonic - monotonic())
    return AssetPreview(
        operation=operation, token=str(reviewed.token), expiresAt=expires.isoformat(),
        effect=effect, pin=_pin(reviewed.pin), rendererVersion=reviewed.renderer,
        destination=request.destination, destinationPath=path, diff=diff, fileChanges=changes,
        localChanges=_changes(reviewed.local_changes) if reviewed.local_changes is not None else None,
    )


@router.post("/apply", response_model=ApplyResult)
def apply(
    project_id: UUID, request: ApplyRequest, transfers: Transfers,
    container: Annotated[BackendContainer, Depends(get_container)],
) -> ApplyResult:
    container.projects.get(project_id)
    try:
        token = UUID(request.token)
    except ValueError:
        raise MutationError("The asset or checkout changed, or the preview expired.", 409, code="stale_preview") from None
    result = transfers.apply_for_project(project_id, token, confirm_replacement=request.confirmReplacement)
    affected = [] if result.transaction_id is None else [
        AffectedTarget(locator=_locator(result.destination), resultingDigest=result.pin.installed_digest),
    ]
    return ApplyResult(affected=affected)


@router.post("/check-updates", response_model=CheckUpdatesResult)
def check_updates(project_id: UUID, request: CheckUpdatesRequest, transfers: Transfers) -> CheckUpdatesResult:
    target = _destination(project_id, request.target)
    _require_ready(transfers, target)
    result = transfers.check_updates(target)
    selection = result.selection
    return CheckUpdatesResult(
        target=request.target, localStatus=result.local_status, sourceStatus=result.source_status,
        availableRevision=selection.revision if selection else None, selectionToken=selection.token if selection else None,
    )


@router.post("/reconnect-source", response_model=ReconnectSourceResult)
def reconnect_source(project_id: UUID, request: ReconnectSourceRequest, transfers: Transfers) -> ReconnectSourceResult:
    target = _destination(project_id, request.target)
    _require_ready(transfers, target)
    source = _source(request.source)
    if isinstance(source, ProjectAssetLocator):
        _require_ready(transfers, source)
    reviewed = transfers.preview_reconnect(
        target, source, verified_revision=request.verifiedRevision, user_harness=request.source.harness,
    )
    pin = transfers.reconnect(target, reviewed.token)
    return ReconnectSourceResult(target=request.target, pin=_pin(pin))
