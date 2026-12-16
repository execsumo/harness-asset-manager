from __future__ import annotations

from concurrent.futures import Executor
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .observations import SkillsHarnessScan


@dataclass(frozen=True)
class SkillsHarnessStatus:
    harness: str
    label: str
    logo_key: str | None
    installed: bool
    managed_root: Path


class SkillsHarnessAdapter(Protocol):
    harness: str
    label: str
    logo_key: str | None
    managed_root: Path

    def status(self) -> SkillsHarnessStatus: ...

    def scan(
        self,
        *,
        cache_cycle: int | None = None,
        package_executor: Executor | None = None,
    ) -> SkillsHarnessScan: ...

    def enable_shared_package(self, package_path: Path, *, scope: str | None = None) -> None: ...

    def disable_shared_package(self, package_dir: str, *, scope: str | None = None) -> None: ...

    def adopt_local_copy(
        self, existing_dir: Path, package_path: Path, *, scope: str | None = None
    ) -> None: ...

    def has_binding(
        self,
        package_dir: str,
        *,
        scope: str | None = None,
        include_discovery: bool = True,
    ) -> bool: ...

    def owns_binding(self, package_path: Path, *, scope: str | None = None) -> bool: ...

    def binding_path(self, package_dir: str, *, scope: str | None = None) -> Path: ...

    def prepare_materialize(
        self, package_dir: str, expected_target: Path, *, scope: str | None = None
    ) -> None: ...

    def materialize_binding(
        self, package_dir: str, source_path: Path, *, scope: str | None = None
    ) -> None: ...

    def prepare_remove(
        self, package_dir: str, *, scope: str | None = None, package_path: Path | None = None
    ) -> None: ...

    def remove_binding(
        self, package_dir: str, *, scope: str | None = None, package_path: Path | None = None
    ) -> None: ...

    def prepare_remove_local_copy(self, path: Path) -> None: ...

    def remove_local_copy(self, path: Path) -> None: ...

    def invalidate(self) -> None: ...


__all__ = ["SkillsHarnessAdapter", "SkillsHarnessStatus"]
