"""Inspect, relocate, or switch the canonical Harness Asset Manager store directory."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal
from uuid import uuid4

from harness_asset_manager.application.agents.ledger import (
    AgentBindingLedger,
    AgentBindingRecord,
)
from harness_asset_manager.application.bootstrap import BootstrapDismissalStore
from harness_asset_manager.application.mutation_audit import MutationAuditJournal
from harness_asset_manager.application.projects.revisions import REVISION_DIRECTORY
from harness_asset_manager.atomic_files import atomic_write_text, file_lock
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness import (
    AgentFileBindingProfile,
    FileTreeBindingProfile,
    HarnessKernelService,
)
from harness_asset_manager.paths import AppPaths, StoreSource
from harness_asset_manager.portable_paths import to_portable_path
from harness_asset_manager.store_config import (
    ensure_default_gitignore,
    expand_user_path,
    save_configured_store_dir,
)

_TOP_LEVEL_PORTABLE_FILES = (
    "skills-manifest.json",
    "bindings.json",
    "asset-tags.json",
    "asset-archive.json",
)

_EMPTY_STORE_MARKERS = (
    "skills-manifest.json",
    "bindings.json",
    "asset-tags.json",
    "asset-archive.json",
    "settings.json",
    "mcp/manifest.json",
    "hooks/manifest.json",
    "permissions/manifest.json",
    "permissions/default-policy.json",
    "slash-commands/sync-state.json",
    "configs/manifest.json",
)


@dataclass(frozen=True)
class StoreLocationInfo:
    store_dir: Path
    default_store_dir: Path
    store_config_path: Path
    store_source: StoreSource
    is_custom: bool
    can_change: bool
    change_disabled_reason: str | None = None


@dataclass(frozen=True)
class FailedSymlink:
    link_path: str
    error: str


@dataclass(frozen=True)
class StoreRelocationResult:
    mode: Literal["move", "use"]
    previous_store_dir: Path
    store_dir: Path
    is_custom: bool
    repointed_links: int = 0
    failed_links: tuple[FailedSymlink, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass
class _CopyPlan:
    created_in_dest: list[Path]
    source_files: list[Path]
    source_lock_files: list[Path]
    source_tree_dirs: list[Path]
    source_parent_dirs: list[Path]


def store_change_policy(paths: AppPaths) -> tuple[bool, bool, str | None]:
    """Return ``(is_custom, can_change, disabled_reason)`` for ``paths``."""
    source = paths.store_source
    can_change = source not in ("env", "state_dir")
    disabled_reason: str | None = None
    if source == "env":
        disabled_reason = (
            "Store location is controlled by HARNESS_ASSET_MANAGER_STORE_DIR "
            "or --store-dir for this process."
        )
    elif source == "state_dir":
        disabled_reason = (
            "Store location is isolated by HARNESS_ASSET_MANAGER_STATE_DIR "
            "or --state-dir for this run."
        )
    is_custom = (
        paths.data_dir.resolve(strict=False)
        != paths.default_data_dir.resolve(strict=False)
    )
    return is_custom, can_change, disabled_reason


class StoreLocationService:
    """Moves or switches the active Harness Asset Manager store safely."""

    def __init__(
        self,
        *,
        paths: AppPaths,
        harness_kernel: HarnessKernelService,
        mutation_audit: MutationAuditJournal,
        app_home: Path,
    ) -> None:
        self.paths = paths
        self.harness_kernel = harness_kernel
        self.mutation_audit = mutation_audit
        self.app_home = app_home

    def inspect(self) -> StoreLocationInfo:
        is_custom, can_change, disabled_reason = store_change_policy(self.paths)
        return StoreLocationInfo(
            store_dir=self.paths.data_dir,
            default_store_dir=self.paths.default_data_dir,
            store_config_path=self.paths.store_config_path,
            store_source=self.paths.store_source,
            is_custom=is_custom,
            can_change=can_change,
            change_disabled_reason=disabled_reason,
        )

    def move_store(
        self,
        destination: str | Path,
        *,
        cwd: Path | None = None,
    ) -> StoreRelocationResult:
        with file_lock(self.paths.state_dir / "store-relocate.lock"):
            info = self.inspect()
            if not info.can_change:
                raise MutationError(
                    info.change_disabled_reason or "store location cannot be changed",
                    status=409,
                    code="store_location_locked",
                )

            dest = self._parse_destination(destination, cwd=cwd)
            old_store = self.paths.data_dir
            old_resolved = old_store.resolve(strict=False)
            dest_resolved = dest.resolve(strict=False)
            default_resolved = self.paths.default_data_dir.resolve(strict=False)

            if dest_resolved == old_resolved:
                raise MutationError(
                    "destination is already the active store",
                    status=400,
                    code="invalid_store_path",
                )
            if dest_resolved.is_relative_to(old_resolved) or old_resolved.is_relative_to(dest_resolved):
                raise MutationError(
                    "destination cannot be inside or contain the current store",
                    status=400,
                    code="invalid_store_path",
                )
            if (dest.is_symlink() and not dest.is_dir()) or (dest.exists() and not dest.is_dir()):
                raise MutationError(
                    f"destination exists and is not a directory: {dest}",
                    status=400,
                    code="invalid_store_path",
                )
            if dest.is_dir():
                if dest_resolved == default_resolved:
                    if _has_portable_store_content(dest):
                        raise MutationError(
                            "destination directory is not empty; choose an empty directory to move, "
                            "or switch to it as an existing store",
                            status=409,
                            code="destination_not_empty",
                        )
                elif any(dest.iterdir()):
                    raise MutationError(
                        "destination directory is not empty; choose an empty directory to move, "
                        "or switch to it as an existing store",
                        status=409,
                        code="destination_not_empty",
                    )

            created_dest = not dest.exists()
            copy_plan = _CopyPlan(
                created_in_dest=[],
                source_files=[],
                source_lock_files=[],
                source_tree_dirs=[],
                source_parent_dirs=[],
            )
            try:
                self._copy_portable_store(old_store, dest, copy_plan)
                _rewrite_bindings_ledger(
                    dest / "bindings.json",
                    old_store=old_store,
                    new_store=dest,
                    app_home=self.app_home,
                )
                _normalize_configs_manifest(
                    dest / "configs" / "manifest.json",
                    app_home=self.app_home,
                )
                if not (dest / ".gitignore").exists():
                    ensure_default_gitignore(dest)
                    if (dest / ".gitignore").exists():
                        copy_plan.created_in_dest.append(dest / ".gitignore")
                else:
                    ensure_default_gitignore(dest)

                save_configured_store_dir(
                    self.paths.store_config_path,
                    None if dest_resolved == default_resolved else dest,
                    home=self.app_home,
                )
            except BaseException as error:
                _rollback_dest(copy_plan.created_in_dest, dest=dest, created_dest=created_dest)
                if isinstance(error, MutationError):
                    raise
                raise MutationError(
                    f"unable to move store to {dest}: {error}",
                    status=500,
                    code="store_copy_failed",
                ) from error

            repointed_links, failed_links = self._repoint_harness_symlinks(old_store, dest)
            warnings: list[str] = []
            if not failed_links:
                self._cleanup_old_portable_items(old_store, copy_plan)
            else:
                warnings.append(
                    "Some harness symlinks could not be repointed; previous store files were "
                    "kept so existing links remain valid."
                )

            self._record_audit(
                operation="move_store",
                parameters={
                    "mode": "move",
                    "previousStoreDir": str(old_store),
                    "storeDir": str(dest),
                    "repointedLinks": repointed_links,
                },
                target_paths=(str(self.paths.store_config_path), str(dest)),
            )
            return StoreRelocationResult(
                mode="move",
                previous_store_dir=old_store,
                store_dir=dest,
                is_custom=dest_resolved != default_resolved,
                repointed_links=repointed_links,
                failed_links=tuple(failed_links),
                warnings=tuple(warnings),
            )

    def use_store(
        self,
        destination: str | Path,
        *,
        create: bool = False,
        cwd: Path | None = None,
    ) -> StoreRelocationResult:
        with file_lock(self.paths.state_dir / "store-relocate.lock"):
            info = self.inspect()
            if not info.can_change:
                raise MutationError(
                    info.change_disabled_reason or "store location cannot be changed",
                    status=409,
                    code="store_location_locked",
                )

            dest = self._parse_destination(destination, cwd=cwd)
            old_store = self.paths.data_dir
            old_resolved = old_store.resolve(strict=False)
            dest_resolved = dest.resolve(strict=False)
            default_resolved = self.paths.default_data_dir.resolve(strict=False)

            if dest.exists() or dest.is_symlink():
                if not dest.is_dir():
                    raise MutationError(
                        f"store path is not a directory: {dest}",
                        status=400,
                        code="invalid_store_path",
                    )
            elif create:
                try:
                    dest.mkdir(parents=True, exist_ok=True)
                except OSError as error:
                    raise MutationError(
                        f"unable to create store directory {dest}: {error}",
                        status=400,
                        code="invalid_store_path",
                    ) from error
            else:
                raise MutationError(
                    f"store directory does not exist: {dest}",
                    status=400,
                    code="store_not_found",
                )

            save_configured_store_dir(
                self.paths.store_config_path,
                None if dest_resolved == default_resolved else dest,
                home=self.app_home,
            )
            ensure_default_gitignore(dest)

            if dest_resolved != old_resolved:
                BootstrapDismissalStore(self.paths.state_dir).reset()

            warnings: list[str] = []
            if _store_looks_empty(dest):
                warnings.append(
                    "Selected directory does not contain existing Harness Asset Manager manifests yet; "
                    "an empty store layout will be initialized there."
                )

            self._record_audit(
                operation="use_store",
                parameters={
                    "mode": "use",
                    "previousStoreDir": str(old_store),
                    "storeDir": str(dest),
                    "create": create,
                },
                target_paths=(str(self.paths.store_config_path), str(dest)),
            )
            return StoreRelocationResult(
                mode="use",
                previous_store_dir=old_store,
                store_dir=dest,
                is_custom=dest_resolved != default_resolved,
                warnings=tuple(warnings),
            )

    def _parse_destination(self, destination: str | Path, *, cwd: Path | None) -> Path:
        try:
            return expand_user_path(destination, home=self.app_home, cwd=cwd)
        except ValueError as error:
            raise MutationError(
                str(error),
                status=400,
                code="invalid_store_path",
            ) from error

    def _copy_portable_store(self, old_store: Path, dest: Path, plan: _CopyPlan) -> None:
        dest.mkdir(parents=True, exist_ok=True)

        top_level_files = list(_TOP_LEVEL_PORTABLE_FILES)
        if (
            self.paths.settings_path.resolve(strict=False)
            == (old_store / "settings.json").resolve(strict=False)
        ):
            top_level_files.append("settings.json")

        for filename in top_level_files:
            _copy_file_if_present(old_store / filename, dest / filename, plan)

        _copy_tree_if_present(old_store / "skills", dest / "skills", plan)
        revisions = old_store / REVISION_DIRECTORY
        if revisions.is_symlink():
            raise MutationError("The project revision directory is a symbolic link.", 409, code="invalid_store_path")
        _copy_tree_if_present(revisions, dest / REVISION_DIRECTORY, plan)

        agents_src = old_store / "agents"
        if agents_src.is_dir():
            plan.source_parent_dirs.append(agents_src)
            agent_files = sorted(entry for entry in agents_src.iterdir() if _is_portable_agent_file(entry))
            if agent_files:
                agents_dest = dest / "agents"
                _ensure_tracked_dir(agents_dest, plan)
                for entry in agent_files:
                    dst = agents_dest / entry.name
                    shutil.copy2(entry, dst)
                    plan.created_in_dest.append(dst)
                    plan.source_files.append(entry)

        slash_src = old_store / "slash-commands"
        if slash_src.is_dir():
            plan.source_parent_dirs.append(slash_src)
            _copy_tree_if_present(slash_src / "commands", dest / "slash-commands" / "commands", plan)
            _copy_file_if_present(slash_src / "sync-state.json", dest / "slash-commands" / "sync-state.json", plan)
            plan.source_lock_files.append(slash_src / ".lock")

        for family in ("mcp", "hooks"):
            family_src = old_store / family
            if family_src.is_dir():
                plan.source_parent_dirs.append(family_src)
                _copy_file_if_present(family_src / "manifest.json", dest / family / "manifest.json", plan)
                _copy_tree_if_present(family_src / "scaffolded", dest / family / "scaffolded", plan)

        perms_src = old_store / "permissions"
        if perms_src.is_dir():
            plan.source_parent_dirs.append(perms_src)
            _copy_file_if_present(perms_src / "manifest.json", dest / "permissions" / "manifest.json", plan)
            _copy_file_if_present(perms_src / "default-policy.json", dest / "permissions" / "default-policy.json", plan)

        configs_src = old_store / "configs"
        if configs_src.is_dir():
            plan.source_parent_dirs.append(configs_src)
            _copy_file_if_present(configs_src / "manifest.json", dest / "configs" / "manifest.json", plan)

    def _repoint_harness_symlinks(
        self,
        old_store: Path,
        dest: Path,
    ) -> tuple[int, list[FailedSymlink]]:
        context = self.harness_kernel.context
        skill_roots: list[tuple[Path, int]] = []
        for binding in self.harness_kernel.bindings_for_family("skills"):
            profile = binding.profile
            if not isinstance(profile, FileTreeBindingProfile):
                continue
            max_depth = 2 if profile.layout == "categorized" else 1
            skill_roots.append((profile.resolve_managed_root(context), max_depth))
            for root in profile.discovery_roots:
                skill_roots.append((root.path_resolver(context), max_depth))
            if profile.dynamic_roots_resolver is not None:
                for root in profile.dynamic_roots_resolver(context):
                    skill_roots.append((root.path_resolver(context), max_depth))

        agent_roots: list[tuple[Path, int]] = []
        for binding in self.harness_kernel.bindings_for_family("agents"):
            profile = binding.profile
            if (
                isinstance(profile, AgentFileBindingProfile)
                and profile.unavailable_reason is None
                and profile.output_dir_resolver is not None
            ):
                agent_roots.append((profile.resolve_output_dir(context), 1))

        old_logical_roots = {
            subdir: Path(os.path.normpath(str(old_store / subdir)))
            for subdir in ("skills", "agents")
        }
        old_resolved_roots = {
            subdir: (old_store / subdir).resolve(strict=False)
            for subdir in ("skills", "agents")
        }
        dest_resolved = dest.resolve(strict=False)

        visited_links: set[Path] = set()
        repointed = 0
        failed: list[FailedSymlink] = []

        for root, max_depth in (*skill_roots, *agent_roots):
            for link in _iter_symlinks(root, max_depth=max_depth):
                normalized_link = Path(os.path.normpath(str(link)))
                if normalized_link in visited_links:
                    continue
                visited_links.add(normalized_link)

                match = _match_store_target(
                    link,
                    old_logical_roots=old_logical_roots,
                    old_resolved_roots=old_resolved_roots,
                )
                if match is None:
                    continue
                subdir, rel = match
                new_target = dest_resolved / subdir / rel
                if not new_target.exists():
                    continue
                try:
                    _atomic_replace_symlink(link, new_target)
                    repointed += 1
                except OSError as error:
                    failed.append(FailedSymlink(link_path=str(link), error=str(error)))

        return repointed, failed

    def _cleanup_old_portable_items(self, old_store: Path, plan: _CopyPlan) -> None:
        for path in plan.source_files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        for lock_path in plan.source_lock_files:
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass
        for tree in plan.source_tree_dirs:
            shutil.rmtree(tree, ignore_errors=True)
        for parent in plan.source_parent_dirs:
            if parent.is_dir():
                try:
                    if not any(parent.iterdir()):
                        parent.rmdir()
                except OSError:
                    pass

        old_resolved = old_store.resolve(strict=False)
        protected = {
            self.paths.state_dir.resolve(strict=False),
            self.paths.config_dir.resolve(strict=False),
        }
        if old_resolved not in protected and old_store.is_dir():
            for stale_lock in (old_store / ".migration.lock", old_store / "auto-adopt.lock"):
                try:
                    stale_lock.unlink(missing_ok=True)
                except OSError:
                    pass
            try:
                remaining = list(old_store.iterdir())
                if remaining == [old_store / ".gitignore"]:
                    (old_store / ".gitignore").unlink(missing_ok=True)
                    remaining = []
                if not remaining:
                    old_store.rmdir()
            except OSError:
                pass

    def _record_audit(
        self,
        *,
        operation: str,
        parameters: dict[str, object],
        target_paths: tuple[str, ...],
    ) -> None:
        try:
            self.mutation_audit.append(
                family="settings",
                operation=operation,
                parameters=parameters,
                target_paths=target_paths,
                outcome="succeeded",
            )
        except OSError:
            pass


def _is_ephemeral_artifact(name: str) -> bool:
    lower = name.lower()
    if name == ".DS_Store" or name.endswith(
        (".lock", ".tmp", ".temp", ".bak", ".orig", ".rej", ".swp", ".swo")
    ):
        return True
    if name.endswith("~") or name.startswith(".#") or (name.startswith("#") and name.endswith("#")):
        return True
    if ".sync-conflict-" in lower or name.startswith(".sync-conflict-") or ".syncthing." in lower or "syncthing" in lower:
        return True
    if "conflict" in lower and ("." in lower or "(" in lower or "-" in lower or "_" in lower):
        return True
    return False


def _ignore_ephemeral_artifacts(_directory: str, names: list[str]) -> set[str]:
    return {name for name in names if _is_ephemeral_artifact(name)}


def _is_portable_agent_file(entry: Path) -> bool:
    if not entry.is_file() or entry.is_symlink() or _is_ephemeral_artifact(entry.name):
        return False
    if not entry.name.startswith(".") and entry.name.endswith(".md"):
        return True
    return entry.name.startswith(".") and entry.name.endswith(
        (".codex.toml", ".hermes.toml", ".mcp.json")
    )


def _has_portable_store_content(dest: Path) -> bool:
    revisions = dest / REVISION_DIRECTORY
    if revisions.exists() or revisions.is_symlink():
        return True
    for filename in _TOP_LEVEL_PORTABLE_FILES:
        if (dest / filename).exists():
            return True
    if (dest / "settings.json").exists():
        return True
    skills_dir = dest / "skills"
    if skills_dir.is_dir() and any(skills_dir.iterdir()):
        return True
    agents_dir = dest / "agents"
    if agents_dir.is_dir() and any(_is_portable_agent_file(p) for p in agents_dir.iterdir()):
        return True
    if (dest / "slash-commands" / "commands").is_dir() or (dest / "slash-commands" / "sync-state.json").exists():
        return True
    for family in ("mcp", "hooks"):
        if (dest / family / "manifest.json").exists() or (dest / family / "scaffolded").is_dir():
            return True
    if (dest / "permissions" / "manifest.json").exists() or (dest / "permissions" / "default-policy.json").exists():
        return True
    if (dest / "configs" / "manifest.json").exists():
        return True
    return False


def _store_looks_empty(dest: Path) -> bool:
    if (dest / REVISION_DIRECTORY).is_dir():
        return False
    if any((dest / marker).is_file() for marker in _EMPTY_STORE_MARKERS):
        return False
    skills_dir = dest / "skills"
    if skills_dir.is_dir() and any(skills_dir.iterdir()):
        return False
    agents_dir = dest / "agents"
    if agents_dir.is_dir() and any(_is_portable_agent_file(p) for p in agents_dir.iterdir()):
        return False
    commands_dir = dest / "slash-commands" / "commands"
    if commands_dir.is_dir() and any(commands_dir.iterdir()):
        return False
    return True


def _ensure_tracked_dir(path: Path, plan: _CopyPlan) -> None:
    missing: list[Path] = []
    cur = path
    while not cur.exists():
        missing.append(cur)
        cur = cur.parent
    path.mkdir(parents=True, exist_ok=True)
    for item in reversed(missing):
        plan.created_in_dest.append(item)


def _copy_file_if_present(src: Path, dst: Path, plan: _CopyPlan) -> None:
    if not src.is_file():
        return
    _ensure_tracked_dir(dst.parent, plan)
    shutil.copy2(src, dst)
    plan.created_in_dest.append(dst)
    plan.source_files.append(src)
    plan.source_lock_files.append(src.with_suffix(".lock"))


def _copy_tree_if_present(src: Path, dst: Path, plan: _CopyPlan) -> None:
    if not src.is_dir():
        return
    existed = dst.exists()
    if existed:
        before_entries = set(dst.iterdir())
        _ensure_tracked_dir(dst.parent, plan)
        shutil.copytree(
            src,
            dst,
            symlinks=True,
            ignore=_ignore_ephemeral_artifacts,
            dirs_exist_ok=True,
        )
        for item in sorted(set(dst.iterdir()) - before_entries):
            plan.created_in_dest.append(item)
    else:
        _ensure_tracked_dir(dst.parent, plan)
        shutil.copytree(
            src,
            dst,
            symlinks=True,
            ignore=_ignore_ephemeral_artifacts,
        )
        plan.created_in_dest.append(dst)
    plan.source_tree_dirs.append(src)


def _rollback_dest(created_paths: list[Path], *, dest: Path, created_dest: bool) -> None:
    for path in reversed(created_paths):
        try:
            if path.is_symlink() or path.is_file():
                path.unlink(missing_ok=True)
            elif path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            pass
    if created_dest and dest.is_dir():
        try:
            if not any(dest.iterdir()):
                dest.rmdir()
        except OSError:
            pass


def _rewrite_bindings_ledger(
    bindings_path: Path,
    *,
    old_store: Path,
    new_store: Path,
    app_home: Path,
) -> None:
    if not bindings_path.is_file():
        return
    loader = AgentBindingLedger(
        bindings_path,
        home=app_home,
        extra_local_roots=(old_store, new_store),
        store_root=old_store,
    )
    state = loader.load()
    if not state:
        return
    old_resolved = old_store.resolve(strict=False)
    updated_state: dict[str, dict[str, AgentBindingRecord]] = {}
    for slug, records in state.items():
        updated_records: dict[str, AgentBindingRecord] = {}
        for harness, record in records.items():
            target_resolved = record.target.resolve(strict=False)
            if target_resolved.is_relative_to(old_resolved):
                rel = target_resolved.relative_to(old_resolved)
                next_target = new_store / rel
                updated_records[harness] = replace(record, target=next_target)
            else:
                updated_records[harness] = record
        updated_state[slug] = updated_records
    writer = AgentBindingLedger(bindings_path, home=app_home, store_root=new_store)
    writer.write(updated_state)


def _normalize_configs_manifest(manifest_path: Path, *, app_home: Path) -> None:
    if not manifest_path.is_file():
        return
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(payload, dict):
        return
    configs = payload.get("configs")
    if not isinstance(configs, dict):
        return
    changed = False
    for record in configs.values():
        if not isinstance(record, dict):
            continue
        source_file = record.get("sourceFile")
        if not isinstance(source_file, str) or not source_file.strip():
            continue
        converted = to_portable_path(source_file, home=app_home)
        if converted != source_file:
            record["sourceFile"] = converted
            changed = True
    if not changed:
        return
    sorted_payload = {k: payload[k] for k in sorted(payload.keys())}
    atomic_write_text(manifest_path, json.dumps(sorted_payload, indent=2) + "\n")


def _iter_symlinks(root: Path, *, max_depth: int) -> list[Path]:
    if not root.is_dir() or root.is_symlink():
        return []
    links: list[Path] = []

    def _walk(directory: Path, depth: int) -> None:
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for entry in entries:
            if entry.is_symlink():
                links.append(entry)
                continue
            if depth < max_depth and entry.is_dir():
                _walk(entry, depth + 1)

    _walk(root, 1)
    return links


def _match_store_target(
    link: Path,
    *,
    old_logical_roots: dict[str, Path],
    old_resolved_roots: dict[str, Path],
) -> tuple[str, Path] | None:
    try:
        raw_target = Path(os.readlink(link))
    except OSError:
        return None
    raw_abs = (
        Path(os.path.normpath(str(raw_target)))
        if raw_target.is_absolute()
        else Path(os.path.normpath(str(link.parent / raw_target)))
    )
    for subdir, old_logical in old_logical_roots.items():
        try:
            rel = raw_abs.relative_to(old_logical)
            return subdir, rel
        except ValueError:
            pass
    try:
        resolved_target = link.resolve(strict=False)
    except OSError:
        return None
    for subdir, old_resolved in old_resolved_roots.items():
        try:
            rel = resolved_target.relative_to(old_resolved)
            return subdir, rel
        except ValueError:
            pass
    return None


def _atomic_replace_symlink(link: Path, new_target: Path) -> None:
    tmp_link = link.parent / f".{link.name}.repoint-{uuid4().hex}"
    os.symlink(str(new_target), str(tmp_link))
    try:
        os.replace(tmp_link, link)
    except BaseException:
        tmp_link.unlink(missing_ok=True)
        raise


__all__ = [
    "FailedSymlink",
    "StoreLocationInfo",
    "StoreLocationService",
    "StoreRelocationResult",
    "store_change_policy",
]
