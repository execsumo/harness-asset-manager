from __future__ import annotations

from typing import Literal

from harness_asset_manager.harness.binding_targets import harness_of

from .inventory import InventoryEntry

DisplayStatus = Literal["Managed", "Unmanaged"]
HarnessCellState = Literal["enabled", "disabled", "found", "empty"]
StopManagingStatus = Literal["available", "disabled_no_enabled"]


def has_local_changes(entry: InventoryEntry) -> bool:
    return (
        entry.kind == "managed"
        and entry.recorded_revision is not None
        and entry.current_revision is not None
        and entry.recorded_revision != entry.current_revision
    )


def display_status(entry: InventoryEntry) -> DisplayStatus:
    if entry.kind == "unmanaged":
        return "Unmanaged"
    return "Managed"


def attention_message(entry: InventoryEntry) -> str | None:
    if has_local_changes(entry):
        return "Local changes detected. Source updates are disabled."
    return None


def can_manage(entry: InventoryEntry) -> bool:
    return entry.kind == "unmanaged"


def can_update(entry: InventoryEntry) -> bool:
    return entry.kind == "managed" and not has_local_changes(entry) and entry.source.kind == "github"


def read_only_sighting(harness: str | None, scope: str | None) -> bool:
    return scope == "plugin" or (harness == "fx" and scope != "canonical")


def can_delete(entry: InventoryEntry) -> bool:
    if entry.kind == "managed":
        return entry.package_dir is not None and entry.package_path is not None
    return any(
        sighting.kind == "harness"
        and not read_only_sighting(sighting.harness, sighting.scope)
        and not sighting.detail
        and sighting.path is not None
        and (sighting.path.is_dir() or sighting.path.is_symlink())
        for sighting in entry.sightings
    )


def can_stop_managing(entry: InventoryEntry) -> bool:
    return entry.kind == "managed" and entry.package_dir is not None and entry.package_path is not None


def cell_state(entry: InventoryEntry, harness: str) -> HarnessCellState:
    if entry.kind == "unmanaged":
        return "found" if any(
            s.harness is not None and harness_of(s.harness) == harness for s in entry.sightings
            if not s.detail
        ) else "empty"
    sightings = [
        s for s in entry.sightings
        if s.kind == "harness" and s.harness is not None and harness_of(s.harness) == harness and not s.detail
    ]
    if any(s.scope == "canonical" for s in sightings):
        return "enabled"
    if harness == "fx" and sightings:
        return "found"  # fx can load the skill, but HAM does not own an fx binding.
    return "disabled"


def stop_managing_status(entry: InventoryEntry) -> StopManagingStatus | None:
    if not can_stop_managing(entry):
        return None
    if entry.linked_harnesses():
        return "available"
    return "disabled_no_enabled"


def sort_entries(entries: list[InventoryEntry]) -> None:
    order = {
        "Managed": 0,
        "Unmanaged": 1,
    }
    entries.sort(
        key=lambda entry: (
            order[display_status(entry)],
            entry.name.lower(),
            entry.skill_ref,
        )
    )
