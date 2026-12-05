from __future__ import annotations

from fastapi import APIRouter, Depends

from harness_asset_manager.api.deps import get_container, get_user_read_container
from harness_asset_manager.api.schemas import (
    AddMcpServerRequest,
    AdoptMcpRequest,
    DisableMcpServerRequest,
    EnableMcpServerRequest,
    McpApplyConfigResponse,
    McpAvailabilityCheckResponse,
    McpInventoryResponse,
    McpServerDetailResponse,
    McpServerMutationResponse,
    McpServerTagsResponse,
    McpSetHarnessesResultResponse,
    McpUnmanagedByServerResponse,
    OkResponse,
    ReconcileMcpServerRequest,
    SetMcpServerHarnessesRequest,
    SetMcpServerTagsRequest,
)
from harness_asset_manager.application import BackendContainer

router = APIRouter(prefix="/api/mcp")


@router.get("/servers", response_model=McpInventoryResponse)
def list_mcp_servers(
    include_archived: bool = False,
    snapshot: bool = False,
    container: BackendContainer = Depends(get_user_read_container),
) -> dict[str, object]:
    return container.mcp_queries.list_servers(include_archived=include_archived, snapshot=snapshot)


@router.put("/servers/{name}/tags", response_model=McpServerTagsResponse)
def set_mcp_server_tags(
    name: str,
    body: SetMcpServerTagsRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    result = container.mcp_mutations.set_tags(name, body.tags)
    container.invalidation.invalidate_all()
    return result


@router.get("/servers/{name}", response_model=McpServerDetailResponse)
def get_mcp_server(
    name: str,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.mcp_queries.get_server(name)


@router.post("/servers/{name}/availability/check", response_model=McpAvailabilityCheckResponse)
def check_mcp_server_availability(
    name: str,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.mcp_queries.check_availability(name)


@router.post("/servers", response_model=McpServerMutationResponse)
def install_mcp_server(
    body: AddMcpServerRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.mcp_mutations.install_from_marketplace(body.qualified_name)


@router.delete("/servers/{name}", response_model=McpSetHarnessesResultResponse)
def uninstall_mcp_server(
    name: str,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.mcp_mutations.uninstall_server(name)


@router.post("/servers/{name}/enable", response_model=OkResponse)
def enable_mcp_server(
    name: str,
    body: EnableMcpServerRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, bool]:
    return container.mcp_mutations.enable_server(name, body.harness, config=body.config)


@router.post("/servers/{name}/disable", response_model=OkResponse)
def disable_mcp_server(
    name: str,
    body: DisableMcpServerRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, bool]:
    return container.mcp_mutations.disable_server(name, body.harness)


@router.post("/servers/{name}/reconcile", response_model=McpApplyConfigResponse)
def reconcile_mcp_server(
    name: str,
    body: ReconcileMcpServerRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.mcp_mutations.reconcile_server(
        name,
        source_kind=body.source_kind,
        observed_harness=body.observed_harness,
        harnesses=body.harnesses,
    )


@router.post("/servers/{name}/set-harnesses", response_model=McpSetHarnessesResultResponse)
def set_mcp_server_harnesses(
    name: str,
    body: SetMcpServerHarnessesRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.mcp_mutations.set_server_all_harnesses(name, body.target, config=body.config)


@router.get("/unmanaged/by-server", response_model=McpUnmanagedByServerResponse)
def list_unmanaged_by_server(
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.mcp_queries.list_unmanaged_by_server()


@router.post("/unmanaged/adopt", response_model=McpApplyConfigResponse)
def adopt_mcp_server(
    body: AdoptMcpRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.mcp_mutations.adopt(
        body.name,
        observed_harness=body.observed_harness,
        harnesses=body.harnesses,
    )


@router.post("/servers/{name}/archive", response_model=OkResponse)
def archive_mcp_server(name: str, container: BackendContainer = Depends(get_container)) -> dict[str, bool]:
    result = container.mcp_mutations.set_archived(name, archived=True)
    container.invalidation.invalidate_all()
    return result


@router.post("/servers/{name}/unarchive", response_model=OkResponse)
def unarchive_mcp_server(name: str, container: BackendContainer = Depends(get_container)) -> dict[str, bool]:
    result = container.mcp_mutations.set_archived(name, archived=False)
    container.invalidation.invalidate_all()
    return result
