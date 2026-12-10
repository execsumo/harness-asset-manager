from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from pydantic import TypeAdapter

from harness_asset_manager.application.projects.write_settings import (
    ProjectWriteOptions,
)
from harness_asset_manager.atomic_files import atomic_write_text
from harness_asset_manager.paths import AppPaths, resolve_app_paths

MANAGED_PROJECT_WRITES_ENV = "_HARNESSAM_MANAGED_PROJECT_WRITES"


@dataclass(frozen=True)
class RuntimeLaunchOptions:
    project_writes: ProjectWriteOptions
    allow_remote: bool
    trusted_hosts: tuple[str, ...]
    frontend_dist: str | None
    store_dir: str | None
    tailnet: bool
    tailnet_port: int
    hermes_compat: bool

    def arguments(self, *, include_disabled: bool = True) -> list[str]:
        return [
            *(["--allow-remote"] if self.allow_remote else []),
            *[part for host in self.trusted_hosts for part in ("--trusted-host", host)],
            *(["--frontend-dist", self.frontend_dist] if self.frontend_dist is not None else []),
            *(["--store-dir", self.store_dir] if self.store_dir is not None else []),
            "--tailnet" if self.tailnet else "--no-tailnet",
            "--tailnet-port", str(self.tailnet_port),
            "--hermes-compat" if self.hermes_compat else "--no-hermes-compat",
            *self.project_writes.arguments(include_disabled=include_disabled),
        ]


_LAUNCH_OPTIONS = TypeAdapter(RuntimeLaunchOptions)


@dataclass(frozen=True)
class RuntimeState:
    pid: int
    host: str
    port: int
    base_url: str
    version: str
    executable: str
    started_at: float
    launch: RuntimeLaunchOptions | None = None


def runtime_state_path(env: dict[str, str] | None = None) -> Path:
    return resolve_app_paths(env).runtime_state_path


def runtime_log_path(env: dict[str, str] | None = None) -> Path:
    return resolve_app_paths(env).server_log_path


def load_runtime_state(env: dict[str, str] | None = None) -> RuntimeState | None:
    return _read_runtime_state(runtime_state_path(env))


def _read_runtime_state(path: Path) -> RuntimeState | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_bytes())
        if not isinstance(payload, dict):
            return None
        launch = None
        if payload.get("launch") is not None:
            try:
                launch = _LAUNCH_OPTIONS.validate_json(json.dumps(payload["launch"]), strict=True)
            except ValueError:
                pass  # Retain process ownership and use legacy safe launch defaults.
        return RuntimeState(
            pid=int(payload["pid"]),
            host=str(payload["host"]),
            port=int(payload["port"]),
            base_url=str(payload["base_url"]),
            version=str(payload["version"]),
            executable=str(payload["executable"]),
            started_at=float(payload.get("started_at", time.time())),
            launch=launch,
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_runtime_state(state: RuntimeState, env: dict[str, str] | None = None) -> Path:
    path = runtime_state_path(env)
    _write_runtime_state(path, state)
    return path


def _write_runtime_state(path: Path, state: RuntimeState) -> None:
    atomic_write_text(path, json.dumps(asdict(state), indent=2, sort_keys=True) + "\n")


def record_live_project_writes(paths: AppPaths, options: ProjectWriteOptions) -> None:
    """Keep managed restart flags in sync without applying pending CLI settings."""
    path = paths.runtime_state_path
    state = _read_runtime_state(path)
    if state is not None and state.pid == os.getpid() and state.launch is not None:
        _write_runtime_state(path, replace(state, launch=replace(state.launch, project_writes=options)))


def clear_runtime_state(env: dict[str, str] | None = None) -> None:
    path = runtime_state_path(env)
    if path.exists():
        path.unlink()
