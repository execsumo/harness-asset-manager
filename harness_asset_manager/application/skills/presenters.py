from __future__ import annotations

from harness_asset_manager.application.agents.attachments import AgentAttachment

from .conformance import check_skill_conformance
from .inventory import (
    InventoryColumn,
    InventoryEntry,
    InventorySighting,
    SkillInventory,
)
from .policy import (
    attention_message,
    can_delete,
    can_manage,
    cell_state,
    display_status,
    read_only_sighting,
    stop_managing_status,
)


def skill_agent_attachments(
    entry: InventoryEntry, attachments_by_slug: dict[str, tuple[AgentAttachment, ...]],
) -> tuple[AgentAttachment, ...]:
    # Agent frontmatter names the managed package folder, not its `shared:` ref
    # or any unmanaged copy with the same folder name.
    if entry.kind != "managed" or entry.package_dir is None:
        return ()
    return attachments_by_slug.get(entry.package_dir, ())


def skills_page_payload(
    inventory: SkillInventory,
    tags: dict[str, list[str]] | None = None,
    attachments: dict[str, tuple[AgentAttachment, ...]] | None = None,
    agent_options: tuple[AgentAttachment, ...] | None = None,
) -> dict[str, object]:
    tags_map = tags or {}
    attachments_map = attachments or {}
    counts = {
        "managed": sum(1 for entry in inventory.entries if display_status(entry) == "Managed"),
        "unmanaged": sum(1 for entry in inventory.entries if display_status(entry) == "Unmanaged"),
    }
    return {
        "summary": counts,
        "harnessColumns": [column_payload(column) for column in inventory.columns],
        "agentOptions": [
            {"ref": attachment.ref, "name": attachment.name, "role": attachment.role}
            for attachment in (agent_options or ())
        ],
        "rows": [
            row_payload(
                entry,
                inventory.columns,
                tags=tags_map.get(entry.skill_ref, []),
                agents=skill_agent_attachments(entry, attachments_map),
            )
            for entry in inventory.entries
        ],
    }


def skill_detail_payload(
    entry: InventoryEntry,
    *,
    columns: tuple[InventoryColumn, ...],
    document_markdown: str | None,
    metadata: list[dict[str, str]] | None = None,
    source_links: dict[str, str | None] | None,
    tags: list[str] | None = None,
    agents: tuple[AgentAttachment, ...] | None = None,
) -> dict[str, object]:
    return {
        "skillRef": entry.skill_ref,
        "name": entry.name,
        "description": entry.description,
        "displayStatus": display_status(entry),
        "attentionMessage": attention_message(entry),
        "tags": tags or [],
        "agents": [{"ref": a.ref, "name": a.name, "role": a.role} for a in (agents or [])],
        "actions": {
            "canManage": can_manage(entry),
            "stopManagingStatus": stop_managing_status_payload(entry),
            "stopManagingHarnessLabels": linked_harness_labels(entry, columns),
            "canDelete": can_delete(entry),
            "deleteHarnessLabels": deletable_harness_labels(entry, columns),
        },
        "harnessCells": [cell_payload(entry, column) for column in columns],
        "locations": [sighting_payload(sighting) for sighting in entry.detail_sightings()],
        "linkedTargets": sorted(entry.linked_targets()),
        "sourceLinks": source_links,
        "documentMarkdown": document_markdown,
        "metadata": metadata or [],
        # The whole package, not just SKILL.md: adoption copies the folder, so a
        # user has to be able to see what else came with it before running it.
        "packageFiles": list(entry.files),
        "conformance": conformance_payload(entry),
    }


def source_status_payload(update_status: str | None) -> dict[str, object]:
    return {"updateStatus": update_status}


def column_payload(column: InventoryColumn) -> dict[str, object]:
    return {
        "harness": column.harness,
        "label": column.label,
        "logoKey": column.logo_key,
        "installed": column.installed,
    }


def skill_slug(entry: InventoryEntry) -> str | None:
    """The package folder name, which is how projects name the same skill.

    The display ``name`` comes from frontmatter (or the first heading) and can differ.
    """
    if entry.package_dir:
        return entry.package_dir
    for sighting in entry.detail_sightings():
        if sighting.path is not None:
            return sighting.path.name
    return None


def row_payload(
    entry: InventoryEntry,
    columns: tuple[InventoryColumn, ...],
    tags: list[str] | None = None,
    agents: tuple[AgentAttachment, ...] | None = None,
) -> dict[str, object]:
    return {
        "skillRef": entry.skill_ref,
        "name": entry.name,
        "slug": skill_slug(entry),
        "description": entry.description,
        "displayStatus": display_status(entry),
        "tags": tags or [],
        "agents": [{"ref": a.ref, "name": a.name, "role": a.role} for a in (agents or [])],
        "actions": {
            "canManage": can_manage(entry),
            "canStopManaging": stop_managing_status(entry) == "available",
            "canDelete": can_delete(entry),
        },
        "cells": [cell_payload(entry, column) for column in columns],
        "linkedTargets": sorted(entry.linked_targets()),
        "conformance": conformance_payload(entry),
    }


def conformance_payload(entry: InventoryEntry) -> list[dict[str, str]]:
    """Where this skill departs from the Agent Skills spec. Never blocks anything.

    Rides both the row and the detail payload: the Overview builds its notices from
    the list, and asking it to fetch a detail per skill to find out would be absurd.
    """
    return [
        {"code": issue.code, "message": issue.message}
        for issue in check_skill_conformance(
            name=entry.name,
            name_declared=entry.name_declared,
            description=entry.description,
            package_dir=entry.package_dir,
        )
    ]


def cell_payload(entry: InventoryEntry, column: InventoryColumn) -> dict[str, object]:
    state = cell_state(entry, column.harness)
    # `interactive` is the single source of truth for "this cell can be
    # flipped right now". It requires both a toggleable state and a
    # harness-specific skills capability, which may be a CLI or an app
    # installation depending on that harness. Every consumer downstream
    # (card counts, board bucketing, harness chip stack) reads
    # `interactive` and is correct for free.
    is_interactive = state in {"enabled", "disabled"} and column.installed
    return {
        "harness": column.harness,
        "label": column.label,
        "logoKey": column.logo_key,
        "state": state,
        "interactive": is_interactive,
    }


def sighting_payload(sighting: InventorySighting) -> dict[str, str | None]:
    return {
        "kind": sighting.kind,
        "harness": sighting.harness,
        "label": sighting.label,
        "scope": sighting.scope,
        "path": str(sighting.path) if sighting.path is not None else None,
        "revision": sighting.revision,
        "sourceKind": sighting.source.kind,
        "sourceLocator": sighting.source.locator,
        "detail": sighting.detail or None,
    }


def linked_harness_labels(entry: InventoryEntry, columns: tuple[InventoryColumn, ...]) -> list[str]:
    linked_harnesses = entry.linked_harnesses()
    return [column.label for column in columns if column.harness in linked_harnesses]


def deletable_harness_labels(entry: InventoryEntry, columns: tuple[InventoryColumn, ...]) -> list[str]:
    if entry.kind == "managed":
        return linked_harness_labels(entry, columns)
    linked_harnesses = {
        sighting.harness.split(":", 1)[0]
        for sighting in entry.sightings
        if sighting.kind == "harness"
        and sighting.harness is not None
        and not read_only_sighting(sighting.harness, sighting.scope)
        and not sighting.detail
        and sighting.path is not None
    }
    return [column.label for column in columns if column.harness in linked_harnesses]


def stop_managing_status_payload(entry: InventoryEntry) -> str | None:
    from .policy import stop_managing_status

    return stop_managing_status(entry)
