"""Recognize project publication targets without granting replay authority."""

from __future__ import annotations

from pathlib import PurePosixPath

from harness_asset_manager.harness.catalog import PROJECT_CAPABILITIES

from .filesystem import PublicationPurpose
from .lockfile import LOCKFILE_NAME, LockfileError, project_asset_path
from .preference_transactions import SETTINGS_PATH

_LOCKFILE = PurePosixPath(LOCKFILE_NAME)


def known_project_targets(purpose: PublicationPurpose, paths: tuple[PurePosixPath, ...]) -> bool:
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
