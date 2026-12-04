"""Recognize project publication targets without granting replay authority."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from harness_asset_manager.harness.catalog import PROJECT_CAPABILITIES

from .lockfile import LOCKFILE_NAME, LockfileError, project_asset_path
from .preference_transactions import SETTINGS_PATH

if TYPE_CHECKING:
    from .filesystem import PublicationPurpose

_LOCKFILE = PurePosixPath(LOCKFILE_NAME)


def known_project_edit_target(target: PurePosixPath, primary: PurePosixPath) -> bool:
    if not target.parts or not primary.is_relative_to(target):
        return False
    for capability in PROJECT_CAPABILITIES:
        template = PurePosixPath(capability.path_template)
        if capability.family == "skills":
            if primary.name != "SKILL.md":
                continue
            asset = primary.parent
        elif capability.harness == "claude" and capability.family in {"agents", "slash_commands"}:
            asset = primary
        else:
            continue
        if asset.parent != template.parent:
            continue
        try:
            if asset == project_asset_path(capability.harness, capability.family, asset.name.removesuffix(template.suffix)):
                return True
        except LockfileError:
            continue
    return False


def known_project_targets(
    purpose: PublicationPurpose, paths: tuple[PurePosixPath, ...], logical_paths: tuple[PurePosixPath, ...],
) -> bool:
    if purpose == "project_asset_edit":
        return len(paths) == len(logical_paths) == 1 and known_project_edit_target(paths[0], logical_paths[0])
    if purpose == "copy_preferences":
        return paths in {(SETTINGS_PATH,), (SETTINGS_PATH.parent,)}
    if purpose != "asset_transfer" or len(paths) != 2 or paths[-1] != _LOCKFILE:
        # Lockfile-only linking does not journal the linked asset's state.
        return False
    target = paths[0]
    for capability in PROJECT_CAPABILITIES:
        if capability.family == "configs":
            continue
        template = PurePosixPath(capability.path_template)
        if target in template.parents:
            return True  # A missing canonical parent is created as an atomic subtree.
        if target.parent != template.parent:
            continue
        suffix = template.suffix
        try:
            if target == project_asset_path(capability.harness, capability.family, target.name.removesuffix(suffix)):
                return True
        except LockfileError:
            continue
    return False
