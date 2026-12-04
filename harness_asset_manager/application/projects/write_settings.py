"""Device-local startup opt-ins shared by the runtime and Projects settings API."""

from __future__ import annotations

import json
import stat
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

from harness_asset_manager.atomic_files import atomic_write_text, file_lock
from harness_asset_manager.errors import MutationError
from harness_asset_manager.paths import AppPaths

from .registry import registry_path

PROJECT_WRITE_FLAGS = {
    "enable_project_transfers": "project-transfers",
    "enable_project_user_imports": "project-user-imports",
    "enable_project_preference_copies": "project-preference-copies",
}


@dataclass(frozen=True)
class ProjectWriteOptions:
    enable_project_transfers: bool = False
    enable_project_user_imports: bool = False
    enable_project_preference_copies: bool = False

    def arguments(self, *, include_disabled: bool = True) -> list[str]:
        return [
            f"--{'enable' if enabled else 'disable'}-{flag}"
            for key, flag in PROJECT_WRITE_FLAGS.items()
            if (enabled := getattr(self, key)) or include_disabled
        ]

    @classmethod
    def from_payload(cls, payload: object) -> ProjectWriteOptions:
        if not isinstance(payload, dict):
            raise ValueError("Expected a project write settings object.")
        values = {field.name: payload.get(field.name, False) for field in fields(cls)}
        if not all(type(value) is bool for value in values.values()):
            raise ValueError("Expected boolean project write settings.")
        return cls(**values)


def _settings_path(paths: AppPaths) -> Path:
    registry = registry_path(paths.state_dir, paths.data_dir, paths.default_data_dir)
    if registry is None:
        raise MutationError("Device-local project settings storage is unavailable.", 503)
    return registry.with_name("project-write-settings.json")


def _check_file(path: Path) -> None:
    if path.parent.resolve() != path.parent:
        raise ValueError("Project settings require a direct local directory.")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Project settings require regular single-link files.")


def _load(path: Path) -> ProjectWriteOptions:
    _check_file(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ProjectWriteOptions()
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError("Invalid project write settings version.")
    return ProjectWriteOptions.from_payload(data)


def read_project_write_settings(paths: AppPaths) -> ProjectWriteOptions:
    try:
        return _load(_settings_path(paths))
    except (OSError, ValueError, RuntimeError):
        raise MutationError("Device-local project settings could not be read.", 503) from None


def update_project_write_settings(paths: AppPaths, overrides: dict[str, bool]) -> ProjectWriteOptions:
    try:
        path = _settings_path(paths)
        lock = path.with_suffix(".lock")
        _check_file(lock)
        with file_lock(lock):
            options = replace(_load(path), **overrides)
            atomic_write_text(path, json.dumps({"version": 1, **asdict(options)}, indent=2) + "\n")
            return options
    except (OSError, ValueError, RuntimeError):
        raise MutationError("Device-local project settings could not be updated.", 503) from None
