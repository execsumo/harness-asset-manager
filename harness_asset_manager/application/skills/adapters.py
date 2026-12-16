from __future__ import annotations

import filecmp
import json
import shutil
from concurrent.futures import Executor, ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, ContextManager
from uuid import uuid4

from harness_asset_manager.application.materialized_binding import (
    MARKER,
    MaterializedBinding,
    directory_revision,
)
from harness_asset_manager.config_document import (
    ConfigDocumentError,
    load_config_document,
)
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness import (
    FileTreeAvailability,
    FileTreeBindingProfile,
    FileTreeLayout,
    HarnessKernelService,
)
from harness_asset_manager.harness.binding_targets import BindingTarget
from harness_asset_manager.harness.contracts import InstallProbe, is_cli_available

from .contracts import SkillsHarnessAdapter, SkillsHarnessStatus
from .identity import SourceDescriptor
from .manifest import load_skill_store_manifest
from .observations import SkillLinkIssue, SkillObservation, SkillsHarnessScan
from .package import SkillPackageCache, SkillParseError, find_skill_roots

DEFAULT_HERMES_MANAGED_CATEGORY = "harnessam"
LEGACY_HERMES_MANAGED_CATEGORY = "harness-asset-manager"


class FileTreeSkillsAdapter(SkillsHarnessAdapter):
    def __init__(
        self,
        *,
        harness: str,
        label: str,
        logo_key: str | None,
        install_probe: InstallProbe,
        path_env: str | None,
        managed_root: Path,
        discovery_roots: tuple["_ResolvedRoot", ...],
        availability: FileTreeAvailability,
        app_probe_paths: tuple[Path, ...],
        layout: FileTreeLayout = "flat",
        default_category: str | None = None,
        data_dir: Path | None = None,
        package_cache: SkillPackageCache | None = None,
        dynamic_roots_provider: Callable[[], tuple["_ResolvedRoot", ...]] | None = None,
        scoped_root_resolver: Callable[[str], Path] | None = None,
    ) -> None:
        self.harness = harness
        self.label = label
        self.logo_key = logo_key
        self._install_probe = install_probe
        self._path_env = path_env
        self.managed_root = managed_root
        self._discovery_roots = self._dedupe_roots(discovery_roots)
        self._availability = availability
        self._app_probe_paths = app_probe_paths
        self._layout = layout
        self._default_category = default_category or DEFAULT_HERMES_MANAGED_CATEGORY
        self._data_dir = data_dir
        self._package_cache = package_cache or SkillPackageCache()
        if dynamic_roots_provider is None and self.harness == "claude":
            self._dynamic_roots_provider = self._default_claude_dynamic_roots
        else:
            self._dynamic_roots_provider = dynamic_roots_provider
        self._scoped_root_resolver = scoped_root_resolver

    def _default_claude_dynamic_roots(self) -> tuple["_ResolvedRoot", ...]:
        """Keep direct adapter construction compatible with Claude plugin discovery."""
        claude_dir = self.managed_root.parent
        home = claude_dir.parent
        from harness_asset_manager.harness.claude_plugins import (
            resolve_claude_plugin_roots,
        )
        from harness_asset_manager.harness.resolution import resolve_context

        context = resolve_context({"HOME": str(home)})
        return tuple(
            _ResolvedRoot(
                kind=root.kind,
                scope=root.scope,
                label=root.label,
                path=root.path_resolver(context),
                layout=self._layout,
                locator_prefix=root.locator_prefix,
                binding_scope=root.binding_scope,
            )
            for root in resolve_claude_plugin_roots(context)
        )

    def status(self) -> SkillsHarnessStatus:
        return SkillsHarnessStatus(
            harness=self.harness,
            label=self.label,
            logo_key=self.logo_key,
            installed=self._is_installed(),
            managed_root=self.managed_root,
        )

    def scan(
        self,
        *,
        cache_cycle: int | None = None,
        package_executor: Executor | None = None,
    ) -> SkillsHarnessScan:
        active_roots = self._discovery_roots
        if self._dynamic_roots_provider is not None:
            active_roots = self._dedupe_roots(active_roots + self._dynamic_roots_provider())
        hermes_policy = (
            _hermes_scan_policy((self.managed_root, *(root.path for root in active_roots)))
            if self.harness == "hermes"
            else None
        )
        recorded_bindings = self._recorded_binding_targets
        observations, skipped_skill_names = _scan_skill_roots(
            harness=self.harness,
            label=self.label,
            roots=active_roots,
            excluded_skill_names=(
                hermes_policy.excluded_skill_names if hermes_policy is not None else frozenset()
            ),
            hermes_policy=hermes_policy,
            managed_category=self._default_category,
            package_cache=self._package_cache,
            cache_cycle=cache_cycle,
            package_executor=package_executor,
            canonical_store_root=self._canonical_store_root,
            recorded_bindings=recorded_bindings,
        )
        link_issues = _scan_link_issues(
            harness=self.harness,
            label=self.label,
            roots=active_roots,
            managed_category=self._default_category,
            canonical_store_root=self._canonical_store_root,
        )
        excluded_skill_names = set(skipped_skill_names)
        if hermes_policy is not None:
            excluded_skill_names.update(hermes_policy.excluded_skill_names)
        return SkillsHarnessScan(
            harness=self.harness,
            label=self.label,
            logo_key=self.logo_key,
            installed=self._is_installed(),
            skills=tuple(observations),
            excluded_skill_names=tuple(sorted(excluded_skill_names)),
            link_issues=tuple(link_issues),
        )

    @property
    def _canonical_store_root(self) -> Path | None:
        if self._data_dir is None:
            return None
        return self._data_dir / "skills"

    @property
    def _recorded_binding_targets(self) -> dict[str, frozenset[str]]:
        """Read exact binding intent without making it the filesystem truth."""
        if self._data_dir is None:
            return {}
        manifest = load_skill_store_manifest(self._data_dir / "skills-manifest.json")
        return {
            entry.package_dir: frozenset(entry.enabled_harnesses)
            for entry in manifest.entries
        }

    def _self_heal_or_raise(self, existing_link: Path, resolved_target: Path, package_name: str, method: str) -> None:
        """Repoint a symlink if the old target is stale, otherwise raise."""
        if existing_link.resolve() == resolved_target:
            return
        existing_target = existing_link.resolve()
        if self._data_dir is not None and _is_stale_target(existing_target, package_name, self._data_dir):
            existing_link.unlink()
            existing_link.symlink_to(resolved_target)
            return
        if not existing_target.exists():
            existing_link.unlink()
            existing_link.symlink_to(resolved_target)
            return
        raise MutationError(
            f"symlink already exists but points to {existing_target}, not {resolved_target} (use {method})"
        )

    def enable_shared_package(self, package_path: Path, *, scope: str | None = None) -> None:
        resolved_target = package_path.resolve()
        link = self._binding_path(package_path.name, scope=scope, include_discovery=False)
        if link.is_symlink():
            self._self_heal_or_raise(link, resolved_target, package_path.name, "enable_shared_package")
            return
        if link.exists():
            raise MutationError(f"real directory exists at {link}; will not overwrite")
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(resolved_target)

    def disable_shared_package(self, package_dir: str, *, scope: str | None = None) -> None:
        link = self._binding_path(package_dir, scope=scope, include_discovery=True)
        if not link.exists() and not link.is_symlink():
            return
        if not link.is_symlink():
            raise MutationError(f"not a symlink at {link}; will not delete real directory")
        link.unlink()

    def adopt_local_copy(
        self, existing_dir: Path, package_path: Path, *, scope: str | None = None
    ) -> None:
        resolved_target = package_path.resolve()
        if not existing_dir.exists() and not existing_dir.is_symlink():
            raise MutationError(f"directory does not exist: {existing_dir}")
        if not resolved_target.is_dir() or not (resolved_target / "SKILL.md").is_file():
            raise MutationError(
                f"canonical package was not verified on disk: {resolved_target}"
            )
        if existing_dir.is_symlink():
            self._self_heal_or_raise(existing_dir, resolved_target, existing_dir.name, "adopt_local_copy")
            return
        # Rename the user's directory out of the way before creating the link.
        # This makes adoption recoverable if symlink creation fails and avoids
        # deleting the only copy before the binding exists.
        backup = existing_dir.parent / f".{existing_dir.name}.harnessam-adopt-{uuid4().hex}"
        existing_dir.rename(backup)
        try:
            existing_dir.symlink_to(resolved_target)
        except OSError:
            if existing_dir.is_symlink():
                existing_dir.unlink()
            backup.rename(existing_dir)
            raise
        try:
            # Hermes discovers a new link under skills/harnessam on its next
            # invocation; no registration or no-op refresh is required.
            shutil.rmtree(backup)
        except OSError as error:
            if existing_dir.is_symlink():
                existing_dir.unlink()
            if backup.exists():
                backup.rename(existing_dir)
            raise MutationError(f"unable to finish adoption of {existing_dir}: {error}") from error

    def has_binding(
        self,
        package_dir: str,
        *,
        scope: str | None = None,
        include_discovery: bool = True,
    ) -> bool:
        candidate = self._binding_path(package_dir, scope=scope, include_discovery=include_discovery)
        return candidate.exists() or candidate.is_symlink()

    def owns_binding(self, package_path: Path, *, scope: str | None = None) -> bool:
        path = self.binding_path(package_path.name, scope=scope)
        return path.is_symlink() and path.resolve() == package_path.resolve()

    def binding_path(self, package_dir: str, *, scope: str | None = None) -> Path:
        return self._binding_path(package_dir, scope=scope)

    def prepare_materialize(
        self, package_dir: str, expected_target: Path, *, scope: str | None = None
    ) -> None:
        existing_link = self._binding_path(package_dir, scope=scope)
        if not existing_link.exists() and not existing_link.is_symlink():
            raise MutationError(f"directory does not exist: {existing_link}")
        if not existing_link.is_symlink():
            raise MutationError(f"not a symlink at {existing_link}; will not overwrite real directory")
        resolved_target = expected_target.resolve()
        self._self_heal_or_raise(existing_link, resolved_target, package_dir, "prepare_materialize")

    def materialize_binding(
        self, package_dir: str, source_path: Path, *, scope: str | None = None
    ) -> None:
        existing_link = self._binding_path(package_dir, scope=scope)
        resolved_target = source_path.resolve()
        self.prepare_materialize(
            package_dir=package_dir, expected_target=resolved_target, scope=scope
        )

        temp_copy = existing_link.parent / f".{existing_link.name}.materialize-{uuid4().hex}"
        backup_link = existing_link.parent / f".{existing_link.name}.backup-{uuid4().hex}"

        try:
            shutil.copytree(resolved_target, temp_copy)
            existing_link.rename(backup_link)
            temp_copy.rename(existing_link)
        except OSError as error:
            if backup_link.exists() and not existing_link.exists():
                backup_link.rename(existing_link)
            if temp_copy.exists():
                shutil.rmtree(temp_copy, ignore_errors=True)
            raise MutationError(f"unable to restore local copy at {existing_link}: {error}") from error

        if backup_link.exists():
            backup_link.unlink()

    def prepare_remove(
        self, package_dir: str, *, scope: str | None = None, package_path: Path | None = None
    ) -> None:
        link = self._binding_path(package_dir, scope=scope)
        if not link.exists() and not link.is_symlink():
            return
        if link.is_symlink():
            return
        if not _is_identical_copy(link, package_path):
            raise MutationError(f"not a symlink at {link}; will not delete real directory")

    def remove_binding(
        self, package_dir: str, *, scope: str | None = None, package_path: Path | None = None
    ) -> None:
        link = self._binding_path(package_dir, scope=scope)
        if link.is_dir() and not link.is_symlink() and _is_identical_copy(link, package_path):
            # A byte-identical copy of the package being deleted holds no work of its own.
            shutil.rmtree(link)
            return
        self.disable_shared_package(package_dir, scope=scope)

    def prepare_remove_local_copy(self, path: Path) -> None:
        """Validate a discovered unmanaged package before deleting it."""
        if not path.exists() and not path.is_symlink():
            return
        if not path.is_dir() and not path.is_symlink():
            raise MutationError(f"skill path is not a directory: {path}")

    def remove_local_copy(self, path: Path) -> None:
        self.prepare_remove_local_copy(path)
        if path.is_symlink():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)

    def _binding_path(
        self,
        package_dir: str,
        *,
        scope: str | None = None,
        include_discovery: bool = True,
    ) -> Path:
        default = self._default_binding_path(package_dir, scope=scope)
        if default.exists() or default.is_symlink():
            return default
        if scope is not None:
            return default
        roots = (self.managed_root,)
        if include_discovery:
            roots += tuple(
                root.path
                for root in self._discovery_roots
                if root.scope != "canonical" and root.binding_scope is None
            )
        for root in roots:
            if not root.is_dir():
                continue
            directories = self._binding_directories(root)
            for directory in directories:
                candidate = directory / package_dir
                if self._is_existing_binding(candidate):
                    return candidate
            # Only once nothing holds the package under its own name does a link
            # named something else become the best explanation for the binding.
            for directory in directories:
                alias = self._aliased_binding(directory, package_dir)
                if alias is not None:
                    return alias
        return default

    def _binding_directories(self, root: Path) -> tuple[Path, ...]:
        """Every directory under ``root`` where a binding for this harness can sit."""
        if self._layout != "categorized":
            return (root,)
        try:
            entries = sorted(root.iterdir(), key=lambda path: path.name)
        except OSError:
            return ()
        return tuple(
            category_dir
            for category_dir in entries
            if category_dir.is_dir() and not category_dir.name.startswith(".")
        )

    def _is_existing_binding(self, candidate: Path) -> bool:
        """Whether ``candidate`` is this harness's own binding rather than user content.

        Only the search across categories asks this; the default binding path is
        matched before it and keeps its own behaviour. Out in the other categories a
        real directory is the user's own copy, and claiming it here would turn a
        silent no-op into a refusal to touch it.
        """
        if self._layout == "categorized":
            return candidate.is_symlink()
        return candidate.exists() or candidate.is_symlink()

    def _aliased_binding(self, directory: Path, package_dir: str) -> Path | None:
        """Find a link in ``directory`` that binds ``package_dir`` under another name.

        A harness -- or a plugin acting for one -- can name the link whatever it
        likes: agtx binds ``shared-audit`` as ``agtx-shared-audit``. The toggle has to
        recognise that link or disabling it silently does nothing.

        Resolving an alias is what later authorises deleting it, so a link only
        qualifies when its target is under the canonical store -- and
        ``_link_target_is_under`` answers False when that root is unknown, which fails
        this closed. The permissive ``canonical_store_root is None`` fallback that
        ``_is_harness_asset_manager_hermes_binding`` allows is safe there because it
        only classifies a binding; the answer here reaches ``disable_shared_package``,
        which unlinks whatever comes back.
        """
        try:
            entries = sorted(directory.iterdir(), key=lambda path: path.name)
        except OSError:
            return None
        # Sorted, so which link wins is a property of the names on disk rather than
        # of directory order, when a package somehow carries more than one alias.
        for candidate in entries:
            if not candidate.is_symlink() or candidate.name == package_dir:
                continue
            try:
                target = candidate.resolve(strict=False)
            except OSError:
                continue
            if target.name != package_dir:
                continue
            if not _link_target_is_under(candidate, self._canonical_store_root):
                continue
            return candidate
        return None

    def _default_binding_path(self, package_dir: str, *, scope: str | None = None) -> Path:
        root = self.managed_root if scope is None else self._scoped_binding_root(scope)
        if self._layout == "categorized":
            return root / self._default_category / package_dir
        return root / package_dir

    def _scoped_binding_root(self, scope: str) -> Path:
        if self._scoped_root_resolver is None:
            raise MutationError(
                f"{self.harness} does not support scoped skill bindings ({scope!r})"
            )
        try:
            return self._scoped_root_resolver(scope)
        except (OSError, ValueError) as error:
            raise MutationError(
                f"unable to resolve scoped skill binding {self.harness}:{scope}: {error}"
            ) from error

    def invalidate(self) -> None:
        return None

    def _is_installed(self) -> bool:
        cli_available = is_cli_available(self._install_probe, path=self._path_env)
        if self._availability == "cli":
            return cli_available
        if self._availability == "cli_or_app":
            return cli_available or any(path.exists() for path in self._app_probe_paths)
        return cli_available

    def _dedupe_roots(
        self,
        roots: tuple["_ResolvedRoot", ...],
    ) -> tuple["_ResolvedRoot", ...]:
        selected: list[_ResolvedRoot] = []
        seen: set[Path] = set()
        for root in roots:
            path = root.path.resolve(strict=False)
            if path in seen:
                continue
            seen.add(path)
            selected.append(root)
        return tuple(selected)


class MaterializedSkillsAdapter(FileTreeSkillsAdapter):
    """fx's native skills root rejects links; compatibility sightings are read-only."""

    def __init__(self, *, home: Path, **kwargs) -> None:
        super().__init__(**kwargs)
        self._home = home

    def _binding_path(self, package_dir: str, *, scope: str | None = None, include_discovery: bool = True) -> Path:
        return self._default_binding_path(package_dir, scope=scope)

    def scan(self, **kwargs) -> SkillsHarnessScan:
        if not self._is_installed():
            return SkillsHarnessScan(harness=self.harness, label=self.label, logo_key=self.logo_key, installed=False)
        scan = super().scan(**kwargs)
        authorities = [self._home.resolve()]
        settings_path = self.managed_root.parent / "settings.json"
        try:
            settings = load_config_document(settings_path.read_text(encoding="utf-8"), file_format="json")
            configured = settings.get("skill_symlink_authorities")
            if isinstance(configured, list):
                authorities.extend(
                    Path(path).resolve() for path in configured[:32]
                    if isinstance(path, str) and Path(path).is_absolute() and ".." not in Path(path).parts
                )
        except (OSError, ValueError, ConfigDocumentError):
            pass
        skills = []
        for observation in scan.skills:
            path = observation.package.root_path
            if observation.scope != "canonical":
                if path.is_symlink() and not any(_link_target_is_under(path, root) for root in authorities):
                    continue
                skills.append(replace(observation, classification="unmanaged"))
            elif not path.is_symlink() and not (path / "SKILL.md").is_symlink():
                binding = MaterializedBinding(path)
                if binding.marked():
                    try:
                        binding.require_clean()
                        detail = ""
                    except (OSError, ValueError, MutationError):
                        detail = "edited-copy"
                    skills.append(replace(observation, classification="managed", detail=detail))
                else:
                    skills.append(observation)
        return replace(scan, skills=tuple(skills))

    def enable_shared_package(self, package_path: Path, *, scope: str | None = None) -> None:
        self._install(package_path, self.binding_path(package_path.name, scope=scope))

    def is_current_copy(self, package_path: Path, *, scope: str | None = None) -> bool:
        binding = MaterializedBinding(self.binding_path(package_path.name, scope=scope))
        try:
            return binding.require_clean() == directory_revision(package_path)
        except (OSError, ValueError, MutationError):
            return False

    def _install(self, source: Path, target: Path, *, adopt: bool = False) -> None:
        directory_revision(source)  # Reject linked and special files before copying.
        if not (source / "SKILL.md").is_file():
            raise MutationError(f"Missing SKILL.md at {source}", status=409)
        def populate(stage: Path) -> None:
            shutil.copytree(
                source, stage, dirs_exist_ok=True, symlinks=True,
                ignore=lambda directory, _names: {MARKER} if Path(directory) == source else set(),
            )

        MaterializedBinding(target).write(populate, adopt=adopt)

    def adopt_local_copy(self, existing_dir: Path, package_path: Path, *, scope: str | None = None) -> None:
        if existing_dir != self.binding_path(package_path.name, scope=scope):
            raise MutationError("fx can only take ownership of a skill at its native name", status=409)
        self._install(package_path, existing_dir, adopt=True)

    def disable_shared_package(self, package_dir: str, *, scope: str | None = None) -> None:
        MaterializedBinding(self.binding_path(package_dir, scope=scope)).remove()

    def owns_binding(self, package_path: Path, *, scope: str | None = None) -> bool:
        return MaterializedBinding(self.binding_path(package_path.name, scope=scope)).marked()

    def prepare_remove(self, package_dir: str, *, scope: str | None = None, package_path: Path | None = None) -> None:
        path = self.binding_path(package_dir, scope=scope)
        if path.exists() or path.is_symlink():
            MaterializedBinding(path).require_clean()

    def remove_binding(self, package_dir: str, *, scope: str | None = None, package_path: Path | None = None) -> None:
        self.disable_shared_package(package_dir, scope=scope)

    def prepare_materialize(self, package_dir: str, expected_target: Path, *, scope: str | None = None) -> None:
        self.prepare_remove(package_dir, scope=scope)

    def materialize_binding(self, package_dir: str, source_path: Path, *, scope: str | None = None) -> None:
        self.enable_shared_package(source_path, scope=scope)
        MaterializedBinding(self.binding_path(package_dir, scope=scope)).remove(keep_copy=True)

    def prepare_remove_local_copy(self, path: Path) -> None:
        if path.parent != self.managed_root or MaterializedBinding(path).marked():
            raise MutationError(f"fx does not own the unmanaged skill at {path}", status=409)
        super().prepare_remove_local_copy(path)


@dataclass(frozen=True)
class _ResolvedRoot:
    kind: str
    scope: str
    label: str
    path: Path
    layout: FileTreeLayout = "flat"
    locator_prefix: str = ""
    binding_scope: str | None = None


@dataclass(frozen=True)
class _HermesScanPolicy:
    # Non-official Hermes hub installs are the only real Hermes directories
    # Harness Asset Manager should adopt. Local/self-learned Hermes skills are too
    # runtime-specific; bundled and official optional skills are Hermes-owned.
    external_sources: dict[str, SourceDescriptor]
    excluded_skill_names: frozenset[str]


@dataclass(frozen=True)
class _PackageScanCandidate:
    root: _ResolvedRoot
    skill_root: Path
    locator_name: str
    hermes_source: SourceDescriptor | None
    is_harness_asset_manager_binding: bool
    default_source: SourceDescriptor
    classification: str


def _iter_skill_roots(root: _ResolvedRoot):
    prefix = f"{root.locator_prefix}:" if root.locator_prefix else ""
    try:
        if (root.path / "SKILL.md").is_file():
            yield root.path, f"{prefix}{root.path.name}"
            return
    except OSError:
        return
    if root.layout == "flat":
        for skill_root in find_skill_roots(root.path):
            yield skill_root, f"{prefix}{skill_root.name}"
        return
    if not root.path.is_dir():
        return
    try:
        category_dirs = sorted(root.path.iterdir(), key=lambda path: path.name)
    except OSError:
        return
    for category_dir in category_dirs:
        if not category_dir.is_dir() or category_dir.name.startswith("."):
            continue
        for skill_root in find_skill_roots(category_dir):
            yield skill_root, f"{prefix}{category_dir.name}/{skill_root.name}"


def build_skills_adapters(
    kernel: HarnessKernelService,
    *,
    data_dir: Path | None = None,
    package_cache: SkillPackageCache | None = None,
) -> tuple[FileTreeSkillsAdapter, ...]:
    shared_package_cache = package_cache or SkillPackageCache()
    adapters: list[FileTreeSkillsAdapter] = []
    for binding in kernel.bindings_for_family("skills"):
        definition = binding.definition
        profile = binding.profile
        if not isinstance(profile, FileTreeBindingProfile):
            continue
        managed_root = profile.resolve_managed_root(kernel.context)
        resolved_roots = (
            _ResolvedRoot(
                kind="managed-root",
                scope="canonical",
                label="Managed skills root",
                path=managed_root,
                layout=profile.layout,
                binding_scope=None,
            ),
            *tuple(
                _ResolvedRoot(
                    kind=root.kind,
                    scope=root.scope,
                    label=root.label,
                    path=root.path_resolver(kernel.context),
                    layout=profile.layout,
                    locator_prefix=root.locator_prefix,
                    binding_scope=root.binding_scope,
                )
                for root in profile.discovery_roots
            ),
        )
        dynamic_roots_provider = (
            (lambda resolver=profile.dynamic_roots_resolver, ctx=kernel.context, lay=profile.layout: tuple(
                _ResolvedRoot(
                    kind=root.kind,
                    scope=root.scope,
                    label=root.label,
                    path=root.path_resolver(ctx),
                    layout=lay,
                    locator_prefix=root.locator_prefix,
                    binding_scope=root.binding_scope,
                )
                for root in resolver(ctx)
            ))
            if profile.dynamic_roots_resolver is not None
            else None
        )
        adapter_type = MaterializedSkillsAdapter if profile.materialized else FileTreeSkillsAdapter
        optional = {"home": kernel.context.home} if profile.materialized else {}
        adapters.append(
            adapter_type(
                **optional,
                harness=definition.harness,
                label=definition.label,
                logo_key=definition.logo_key,
                install_probe=definition.install_probe,
                path_env=kernel.context.env.get("PATH"),
                managed_root=managed_root,
                discovery_roots=resolved_roots,
                availability=profile.availability,
                app_probe_paths=tuple(
                    resolver(kernel.context) for resolver in profile.app_probe_paths
                ),
                layout=profile.layout,
                default_category=profile.default_category,
                data_dir=data_dir,
                package_cache=shared_package_cache,
                dynamic_roots_provider=dynamic_roots_provider,
                scoped_root_resolver=(
                    lambda scope, profile=profile, ctx=kernel.context: profile.resolve_scoped_root(
                        ctx, scope
                    )
                )
                if profile.scoped_root_resolver is not None
                else None,
            )
        )
    return tuple(adapters)


def scan_all_adapters(
    adapters: tuple[SkillsHarnessAdapter, ...],
    *,
    cache_cycle: int | None = None,
    scan_guard: Callable[[], ContextManager[None]] | None = None,
) -> tuple[SkillsHarnessScan, ...]:
    if not adapters:
        return ()
    with (
        ThreadPoolExecutor(max_workers=len(adapters)) as adapter_executor,
        ThreadPoolExecutor(max_workers=16) as package_executor,
    ):
        def scan_adapter(adapter: SkillsHarnessAdapter) -> SkillsHarnessScan:
            guard = scan_guard() if scan_guard is not None else nullcontext()
            with guard:
                return adapter.scan(
                    cache_cycle=cache_cycle,
                    package_executor=package_executor,
                )

        return tuple(adapter_executor.map(scan_adapter, adapters))


def _scan_skill_roots(
    *,
    harness: str,
    label: str,
    roots: tuple[_ResolvedRoot, ...],
    excluded_skill_names: frozenset[str] = frozenset(),
    hermes_policy: _HermesScanPolicy | None = None,
    managed_category: str = DEFAULT_HERMES_MANAGED_CATEGORY,
    package_cache: SkillPackageCache,
    cache_cycle: int | None,
    package_executor: Executor | None,
    canonical_store_root: Path | None,
    recorded_bindings: dict[str, frozenset[str]] | None = None,
) -> tuple[list[SkillObservation], set[str]]:
    observations: list[SkillObservation] = []
    skipped_skill_names: set[str] = set()
    candidates: list[_PackageScanCandidate] = []
    recorded_bindings = recorded_bindings or {}
    for root in roots:
        for skill_root, locator_name in _iter_skill_roots(root):
            hermes_source = _hermes_external_source(
                hermes_policy,
                package_name=None,
                package_dir=skill_root.name,
                locator_name=locator_name,
            )
            is_harness_asset_manager_binding = (
                _is_harness_asset_manager_hermes_binding(
                    skill_root=skill_root,
                    root=root,
                    locator_name=locator_name,
                    managed_category=managed_category,
                    canonical_store_root=canonical_store_root,
                    recorded_bindings=recorded_bindings,
                )
                if hermes_policy is not None
                else (
                    skill_root.is_symlink()
                    and (
                        canonical_store_root is None
                        or _link_target_is_under(skill_root, canonical_store_root)
                    )
                )
            )
            if hermes_policy is not None and not is_harness_asset_manager_binding and _is_excluded_skill(
                package_name=None,
                package_dir=skill_root.name,
                locator_name=locator_name,
                excluded_skill_names=excluded_skill_names,
            ):
                _record_excluded_skill(
                    skipped_skill_names,
                    package_name=None,
                    package_dir=skill_root.name,
                    locator_name=locator_name,
                )
                continue

            default_source = SourceDescriptor(
                kind="harness-local",
                locator=f"{harness}:{root.scope}:{locator_name}",
            )
            if hermes_source is not None:
                default_source = hermes_source
            elif harness == "hermes" and root.kind == "profile-root":
                # Identical physical copies in two Bot profiles need one
                # fingerprint group.  Their sightings retain exact profile
                # identity through ``hermes:<profile>`` below.
                default_source = SourceDescriptor(
                    kind="harness-local",
                    locator=f"hermes:profile:{skill_root.name}",
                )
            candidates.append(
                _PackageScanCandidate(
                    root=root,
                    skill_root=skill_root,
                    locator_name=locator_name,
                    hermes_source=hermes_source,
                    is_harness_asset_manager_binding=is_harness_asset_manager_binding,
                    default_source=default_source,
                    classification=(
                        "managed" if is_harness_asset_manager_binding else "unmanaged"
                    ),
                )
            )

    def parse_candidate(candidate: _PackageScanCandidate):
        try:
            return package_cache.parse(
                candidate.skill_root,
                default_source=candidate.default_source,
                validation_cycle=cache_cycle,
            )
        except SkillParseError:
            return None

    packages = (
        package_executor.map(parse_candidate, candidates)
        if package_executor is not None
        else map(parse_candidate, candidates)
    )
    for candidate, package in zip(candidates, packages, strict=True):
        if package is None:
            continue
        root = candidate.root
        skill_root = candidate.skill_root
        locator_name = candidate.locator_name
        hermes_source = candidate.hermes_source
        is_harness_asset_manager_binding = candidate.is_harness_asset_manager_binding

        if hermes_policy is not None:
            if not is_harness_asset_manager_binding and _is_excluded_skill(
                package_name=package.declared_name,
                package_dir=skill_root.name,
                locator_name=locator_name,
                excluded_skill_names=excluded_skill_names,
            ):
                _record_excluded_skill(
                    skipped_skill_names,
                    package_name=package.declared_name,
                    package_dir=skill_root.name,
                    locator_name=locator_name,
                )
                continue

            hermes_source = hermes_source or _hermes_external_source(
                hermes_policy,
                package_name=package.declared_name,
                package_dir=skill_root.name,
                locator_name=locator_name,
            )
            if hermes_source is not None and package.source.kind == "harness-local":
                try:
                    package = package_cache.parse(
                        skill_root,
                        default_source=hermes_source,
                        validation_cycle=cache_cycle,
                    )
                except SkillParseError:
                    continue

        observations.append(
            SkillObservation(
                harness=str(BindingTarget(harness, root.binding_scope)),
                label=(
                    root.label
                    if root.scope == "plugin" or root.binding_scope is not None
                    else label
                ),
                scope=root.scope,
                package=package,
                detail=_active_link_detail(
                    skill_root,
                    root=root,
                    canonical_store_root=canonical_store_root,
                ),
                classification=candidate.classification,  # type: ignore[arg-type]
            )
        )
    return observations, skipped_skill_names


def _scan_link_issues(
    *,
    harness: str,
    label: str,
    roots: tuple[_ResolvedRoot, ...],
    managed_category: str,
    canonical_store_root: Path | None,
) -> list[SkillLinkIssue]:
    issues: list[SkillLinkIssue] = []
    categories = (managed_category, LEGACY_HERMES_MANAGED_CATEGORY)
    for root in roots:
        if root.layout != "categorized":
            continue
        for category in categories:
            category_root = root.path / category
            try:
                children = tuple(category_root.iterdir())
            except OSError:
                continue
            for link in children:
                if not link.is_symlink():
                    continue
                detail = _active_link_detail(
                    link,
                    root=root,
                    canonical_store_root=canonical_store_root,
                )
                if detail not in {"broken-link", "stale-link"}:
                    continue
                issues.append(
                    _link_issue(
                        harness=harness,
                        label=label,
                        root=root,
                        path=link,
                        detail=detail,
                    )
                )

        archive_root = root.path / ".archive"
        try:
            archived = tuple(archive_root.iterdir())
        except OSError:
            continue
        for link in archived:
            if not link.is_symlink():
                continue
            if _link_target_is_under(link, canonical_store_root):
                issues.append(
                    _link_issue(
                        harness=harness,
                        label=label,
                        root=root,
                        path=link,
                        detail="detached-link",
                    )
                )
    return issues


def _link_issue(
    *,
    harness: str,
    label: str,
    root: _ResolvedRoot,
    path: Path,
    detail: str,
) -> SkillLinkIssue:
    return SkillLinkIssue(
        package_dir=path.name,
        harness=str(BindingTarget(harness, root.binding_scope)),
        label=root.label if root.binding_scope is not None else label,
        scope=root.scope,
        path=path,
        detail=detail,  # type: ignore[arg-type]
        source=SourceDescriptor(kind="shared-store", locator=f"shared-store:{path.name}"),
    )


def _active_link_detail(
    path: Path,
    *,
    root: _ResolvedRoot,
    canonical_store_root: Path | None,
) -> str:
    if not path.is_symlink():
        return ""
    if not path.exists():
        return "broken-link"
    if root.scope == "canonical" and canonical_store_root is not None and not _link_target_is_under(
        path, canonical_store_root
    ):
        return "stale-link"
    return ""


def _link_target_is_under(path: Path, root: Path | None) -> bool:
    if root is None:
        return False
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
    except (OSError, ValueError):
        return False
    return True


def _hermes_scan_policy(skills_roots: tuple[Path, ...]) -> _HermesScanPolicy:
    excluded_names: set[str] = set()
    external_sources: dict[str, SourceDescriptor] = {}
    seen: set[Path] = set()
    for skills_root in skills_roots:
        resolved_root = skills_root.resolve(strict=False)
        if resolved_root in seen:
            continue
        seen.add(resolved_root)
        _read_hermes_bundled_manifest(skills_root / ".bundled_manifest", excluded_names)
        _read_hermes_hub_lock(
            skills_root / ".hub" / "lock.json",
            excluded_names=excluded_names,
            external_sources=external_sources,
        )
    return _HermesScanPolicy(
        external_sources=external_sources,
        excluded_skill_names=frozenset(name for name in excluded_names if name),
    )


def _read_hermes_bundled_manifest(path: Path, names: set[str]) -> None:
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        name = line.strip().partition(":")[0].strip()
        if name:
            names.add(name)


def _read_hermes_hub_lock(
    path: Path,
    *,
    excluded_names: set[str],
    external_sources: dict[str, SourceDescriptor],
) -> None:
    if not path.is_file():
        return
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return
    installed = payload.get("installed", {})
    if not isinstance(installed, dict):
        return
    for lock_name, raw_entry in installed.items():
        if not isinstance(raw_entry, dict):
            continue
        install_path = raw_entry.get("install_path")
        names = _hermes_lock_names(str(lock_name), install_path)
        if _is_hermes_official_lock_entry(raw_entry):
            excluded_names.update(names)
            continue
        source = str(raw_entry.get("source", "")).strip() or "hermes-hub"
        identifier = str(raw_entry.get("identifier", "")).strip() or str(lock_name)
        descriptor = SourceDescriptor(kind=source, locator=identifier)
        for name in names:
            external_sources[name] = descriptor


def _is_hermes_official_lock_entry(raw_entry: dict[str, object]) -> bool:
    metadata = raw_entry.get("metadata", {})
    source = str(raw_entry.get("source", ""))
    identifier = str(raw_entry.get("identifier", ""))
    trust_level = str(raw_entry.get("trust_level", ""))
    return (
        source == "official"
        or identifier.startswith("official/")
        or trust_level == "builtin"
        or (isinstance(metadata, dict) and metadata.get("backfilled_from") == "optional-skills")
    )


def _hermes_lock_names(lock_name: str, install_path: object) -> set[str]:
    names = {lock_name} if lock_name else set()
    if isinstance(install_path, str) and install_path:
        names.add(install_path)
        names.add(Path(install_path).name)
    return {name for name in names if name}


def _hermes_external_source(
    hermes_policy: _HermesScanPolicy | None,
    *,
    package_name: str | None,
    package_dir: str,
    locator_name: str,
) -> SourceDescriptor | None:
    if hermes_policy is None:
        return None
    locator_leaf = Path(locator_name).name
    for candidate in (package_name, locator_name, package_dir, locator_leaf):
        if candidate and candidate in hermes_policy.external_sources:
            return hermes_policy.external_sources[candidate]
    return None


def _is_harness_asset_manager_hermes_binding(
    *,
    skill_root: Path,
    root: _ResolvedRoot,
    locator_name: str,
    managed_category: str,
    canonical_store_root: Path | None,
    recorded_bindings: dict[str, frozenset[str]],
) -> bool:
    if not skill_root.is_symlink():
        return False
    if canonical_store_root is not None:
        # A symlink into the canonical store is a managed binding even when an
        # older store has no manifest entry to record binding intent against.
        return _link_target_is_under(skill_root, canonical_store_root)
    target = str(BindingTarget("hermes", root.binding_scope))
    if target in recorded_bindings.get(skill_root.name, frozenset()):
        return True
    # Without a canonical store, direct adapter callers cannot verify the link
    # target. Preserve recorded intent and legacy categorized links in that case.
    return canonical_store_root is None and any(
        locator_name.startswith(f"{category}/")
        for category in {managed_category, LEGACY_HERMES_MANAGED_CATEGORY}
    )


def _record_excluded_skill(
    names: set[str],
    *,
    package_name: str | None,
    package_dir: str,
    locator_name: str,
) -> None:
    locator_leaf = Path(locator_name).name
    for candidate in (package_name, package_dir, locator_name, locator_leaf):
        if candidate:
            names.add(candidate)


def _is_excluded_skill(
    *,
    package_name: str | None,
    package_dir: str,
    locator_name: str,
    excluded_skill_names: frozenset[str],
) -> bool:
    if not excluded_skill_names:
        return False
    locator_leaf = Path(locator_name).name
    return any(
        candidate in excluded_skill_names
        for candidate in (package_name, package_dir, locator_name, locator_leaf)
        if candidate
    )


def _is_stale_target(target: Path, package_name: str, data_dir: Path) -> bool:
    """Check if a symlink target is a known-stale old store location under data_dir.

    Returns True only if the target resolves to one of the old shapes directly
    under data_dir with an exact package_name match:

        data_dir / shared            / <package_name>
        data_dir / packages / local / skills / <package_name>
        data_dir / packages / local / agents / <package_name>
    """
    # Must end with the expected leaf name
    if target.name != package_name:
        return False

    resolved_data = data_dir.resolve()
    parent = target.parent
    # Old shape: data_dir/shared/<package_name>
    if parent.resolve() == (resolved_data / "shared"):
        return True
    # Old shape: data_dir/packages/local/skills/<package_name>
    if parent.resolve() == (resolved_data / "packages" / "local" / "skills"):
        return True
    # Old shape: data_dir/packages/local/agents/<package_name>
    if parent.resolve() == (resolved_data / "packages" / "local" / "agents"):
        return True
    return False


__all__ = ["FileTreeSkillsAdapter", "build_skills_adapters", "scan_all_adapters"]


def _is_identical_copy(candidate: Path, package_path: Path | None) -> bool:
    if package_path is None or not candidate.is_dir() or not package_path.is_dir():
        return False

    def differs(cmp: filecmp.dircmp[str]) -> bool:
        if cmp.left_only or cmp.right_only or cmp.funny_files:
            return True
        _, mismatch, errors = filecmp.cmpfiles(cmp.left, cmp.right, cmp.common_files, shallow=False)
        if mismatch or errors:
            return True
        return any(differs(sub) for sub in cmp.subdirs.values())

    return not differs(filecmp.dircmp(candidate, package_path))
