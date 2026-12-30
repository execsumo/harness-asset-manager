from fastapi import APIRouter, Depends
from pydantic import BaseModel

from harness_asset_manager.api.deps import (
    GuardedUserWrite,
    get_container,
    get_user_read_container,
)
from harness_asset_manager.application import BackendContainer

router = APIRouter(prefix="/api/configs", tags=["configs"])

@router.get("/")
def list_configs(container: BackendContainer = Depends(get_user_read_container)) -> dict:
    # Config queries are already read-only in both modes.
    return container.configs_queries.list_configs()

@router.get("/{harness}/diff")
def get_diff(harness: str, container: BackendContainer = Depends(get_user_read_container)) -> dict:
    return container.configs_queries.get_diff(harness)

@router.post("/capture")
def capture_configs(
    explicit: bool = False,
    harness: str | None = None,
    container: BackendContainer = Depends(get_container),
) -> dict:
    skipped = container.configs_mutations.capture(explicit=explicit, harness=harness)
    return {"status": "ok", "skipped": skipped}

@router.post("/{harness}/restore")
def restore_config(harness: str, container: GuardedUserWrite) -> dict:
    container.configs_mutations.restore(harness)
    return {"status": "ok"}

@router.post("/{harness}/enable")
def enable_config(harness: str, container: GuardedUserWrite) -> dict:
    container.configs_mutations.enable(harness)
    return {"status": "ok"}

@router.post("/{harness}/disable")
def disable_config(harness: str, container: GuardedUserWrite) -> dict:
    container.configs_mutations.disable(harness)
    return {"status": "ok"}

class SetTagsRequest(BaseModel):
    tags: list[str]

@router.put("/{harness}/tags")
def set_config_tags(
    harness: str,
    req: SetTagsRequest,
    container: BackendContainer = Depends(get_container),
) -> dict:
    container.asset_tags.set_tags("configs", harness, req.tags)
    return {"tags": container.asset_tags.get_tags("configs", harness)}
