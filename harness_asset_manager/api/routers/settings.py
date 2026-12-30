from __future__ import annotations

from contextlib import nullcontext

from fastapi import APIRouter, Depends, Request

from harness_asset_manager.api.deps import (
    get_container,
    get_user_read_container,
    reload_app_container,
)
from harness_asset_manager.api.schemas import (
    FailedSymlinkDto,
    RelocateStoreRequest,
    RelocateStoreResponse,
    SetAutoAdoptHarnessesRequest,
    SetAutoAdoptRequest,
    SetDisplayPreferenceRequest,
    SetHarnessSupportRequest,
    SettingsResponse,
    SettingsStorageResponse,
)
from harness_asset_manager.application import BackendContainer
from harness_asset_manager.application.settings.presenters import storage_payload

router = APIRouter(prefix="/api/settings")


@router.get("", response_model=SettingsResponse)
def settings(container: BackendContainer = Depends(get_user_read_container)) -> dict[str, object]:
    return container.settings_queries.get_settings()


@router.put("/harnesses/{harness}/support")
def set_harness_support(
    harness: str,
    body: SetHarnessSupportRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.settings_mutations.set_harness_support(harness, body.enabled)


@router.put("/auto-adopt/{family}")
def set_auto_adopt(
    family: str,
    body: SetAutoAdoptRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.settings_mutations.set_auto_adopt(family, body.enabled)


@router.put("/auto-adopt/{family}/harnesses")
def set_auto_adopt_harnesses(
    family: str,
    body: SetAutoAdoptHarnessesRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.settings_mutations.set_auto_adopt_harnesses(family, body.harnesses)


@router.put("/display/{key}")
def set_display_preference(
    key: str,
    body: SetDisplayPreferenceRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.settings_mutations.set_display_preference(key, body.value)


@router.post("/store/confirm", status_code=204)
def confirm_store_location(container: BackendContainer = Depends(get_container)) -> None:
    container.store_location.confirm_location()


@router.put("/store", response_model=RelocateStoreResponse)
def relocate_store(
    body: RelocateStoreRequest,
    request: Request,
) -> RelocateStoreResponse:
    lock = getattr(request.app.state, "container_reload_lock", None) or nullcontext()
    with lock:
        container = get_container(request)
        if body.mode == "move":
            result = container.store_location.move_store(body.path)
        else:
            result = container.store_location.use_store(body.path, create=body.create)
        new_container = reload_app_container(request.app)
        bootstrap_linkable_count = len(new_container.bootstrap_planner.plan().linkable)
        storage = SettingsStorageResponse(
            **storage_payload(
                new_container.paths,
                platform=new_container.harness_kernel.context.platform,
            )  # type: ignore[arg-type]
        )
        return RelocateStoreResponse(
            ok=True,
            mode=result.mode,
            previousStoreDir=str(result.previous_store_dir),
            storeDir=str(result.store_dir),
            repointedLinks=result.repointed_links,
            failedLinks=[
                FailedSymlinkDto(linkPath=item.link_path, error=item.error)
                for item in result.failed_links
            ],
            warnings=list(result.warnings),
            bootstrapLinkableCount=bootstrap_linkable_count,
            storage=storage,
        )
