from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from harness_asset_manager.api.deps import (
    GuardedUserWrite,
    get_container,
    get_user_read_container,
)
from harness_asset_manager.api.schemas import (
    OkResponse,
    SetSlashCommandTagsRequest,
    SlashCommandDeleteResponse,
    SlashCommandImportRequest,
    SlashCommandListResponse,
    SlashCommandMutationRequest,
    SlashCommandMutationResponse,
    SlashCommandResolveRequest,
    SlashCommandResponse,
    SlashCommandTagsResponse,
    SlashCommandUpdateRequest,
    SlashSyncRequest,
)
from harness_asset_manager.application import BackendContainer

router = APIRouter(prefix="/api/slash-commands")


@router.get("", response_model=SlashCommandListResponse)
def list_slash_commands(
    include_archived: bool = False, snapshot: bool = False,
    container: BackendContainer = Depends(get_user_read_container),
) -> dict[str, object]:
    return container.slash_command_queries.list_commands(include_archived=include_archived, snapshot=snapshot)


@router.put("/{name}/tags", response_model=SlashCommandTagsResponse)
def set_slash_command_tags(
    name: str,
    body: SetSlashCommandTagsRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    result = container.slash_command_mutations.set_tags(name, body.tags)
    container.invalidation.invalidate_all()
    return result


@router.get("/{name}", response_model=SlashCommandResponse)
def get_slash_command(
    name: str, snapshot: bool = False, container: BackendContainer = Depends(get_user_read_container),
) -> dict[str, object]:
    payload = container.slash_command_queries.get_command(name, snapshot=snapshot)
    if payload is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "slash_command_not_found", "error": f"unknown slash command: {name}"},
        )
    return payload


@router.post("", response_model=SlashCommandMutationResponse)
def create_slash_command(
    body: SlashCommandMutationRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.slash_command_mutations.create_command(
        name=body.name,
        description=body.description,
        prompt=body.prompt,
        targets=body.targets,
    )


@router.post("/review/import", response_model=SlashCommandMutationResponse)
def import_slash_command(
    body: SlashCommandImportRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.slash_command_mutations.import_unmanaged_command(
        target=body.target,
        name=body.name,
    )


@router.post("/review/resolve", response_model=SlashCommandMutationResponse)
def resolve_slash_command_review(
    body: SlashCommandResolveRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    return container.slash_command_mutations.resolve_review_command(
        target=body.target,
        name=body.name,
        action=body.action,
    )


@router.put("/{name}", response_model=SlashCommandMutationResponse)
def update_slash_command(
    name: str,
    body: SlashCommandUpdateRequest,
    container: GuardedUserWrite,
) -> dict[str, object]:
    metadata_entries = None
    if body.metadata is not None:
        metadata_entries = [{"key": m.key, "value": m.value} for m in body.metadata]
    return container.slash_command_mutations.update_command(
        name,
        description=body.description,
        prompt=body.prompt,
        targets=body.targets,
        preserve_targets=body.preserveTargets,
        metadata=metadata_entries,
    )


@router.post("/{name}/sync", response_model=SlashCommandMutationResponse)
def sync_slash_command(
    name: str,
    body: SlashSyncRequest,
    container: BackendContainer = Depends(get_container),
) -> dict[str, object]:
    sync = container.slash_command_mutations.sync_command(name, targets=body.targets)
    command = container.slash_command_queries.get_command(name)
    return {"ok": sync["ok"], "command": command, "sync": sync["sync"]}


@router.delete("/{name}", response_model=SlashCommandDeleteResponse)
def delete_slash_command(name: str, container: BackendContainer = Depends(get_container)) -> dict[str, object]:
    return container.slash_command_mutations.delete_command(name)


@router.post("/{name}/unmanage", response_model=OkResponse)
def unmanage_slash_command(name: str, container: BackendContainer = Depends(get_container)) -> dict[str, object]:
    result = container.slash_command_mutations.unmanage_command(name)
    container.invalidation.invalidate_all()
    return result


@router.post("/{name}/archive", response_model=OkResponse)
def archive_slash_command(name: str, container: BackendContainer = Depends(get_container)) -> dict[str, bool]:
    result = container.slash_command_mutations.set_archived(name, archived=True)
    container.invalidation.invalidate_all()
    return result


@router.post("/{name}/unarchive", response_model=OkResponse)
def unarchive_slash_command(name: str, container: BackendContainer = Depends(get_container)) -> dict[str, bool]:
    result = container.slash_command_mutations.set_archived(name, archived=False)
    container.invalidation.invalidate_all()
    return result
