from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from harness_asset_manager.atomic_files import file_lock
from harness_asset_manager.harness import (
    ConfigSubtreeBindingProfile,
    HarnessKernelService,
    HarnessSupportStore,
)
from harness_asset_manager.harness.catalog import _hermes_root
from harness_asset_manager.harness.resolution import resolve_context
from harness_asset_manager.hashing import hash_file
from harness_asset_manager.paths import AppPaths, resolve_app_paths
from harness_asset_manager.store_config import (
    ensure_default_gitignore,
)

from .agents import (
    AgentAuditLog,
    AgentBindingLedger,
    AgentHarnessAdapter,
    AgentInventoryService,
    AgentMutationService,
    AgentReconcileService,
    AgentStore,
    resolve_agent_targets,
)
from .agents.attachments import agent_roster, skill_attachments
from .asset_archive import AssetArchiveStore
from .asset_tags import AssetTagService, AssetTagStore
from .bootstrap import (
    BootstrapApplier,
    BootstrapDismissalStore,
    BootstrapPlanner,
)
from .cli_marketplace import CliMarketplaceCatalog
from .config_auto_adopt import McpAutoAdoptService, ObservedConfigAutoAdoptService
from .configs.mutations import ConfigsMutationService
from .configs.query import ConfigsQueryService
from .configs.service import ConfigsService
from .configs.store import ConfigStore
from .configs.sync_state import ConfigSyncStateStore
from .hooks import (
    HooksMutationService,
    HooksQueryService,
    HooksReadModelService,
    HookStore,
)
from .invalidation import InvalidationFanout
from .marketplace_cache import MarketplaceCache
from .mcp.availability import McpAvailabilityProbe
from .mcp.enrichment import McpEnrichmentService
from .mcp.marketplace import McpMarketplaceCatalog
from .mcp.mutations import McpMutationService
from .mcp.planner import McpAdoptionPlanner
from .mcp.query import McpQueryService
from .mcp.read_models import McpReadModelService
from .mcp.store import McpServerStore
from .mutation_audit import (
    AuditedMutationService,
    MutationAuditJournal,
    MutationPathTracker,
)
from .permissions import (
    PermissionsMutationService,
    PermissionsQueryService,
    PermissionsReadModelService,
    PermissionStore,
)
from .permissions.default_policy import default_policy_path
from .projects.registry import ProjectRegistry, registry_path
from .scaffold import ScaffoldService
from .settings import (
    AutoAdoptStore,
    SettingsMutationService,
    SettingsQueryService,
    StoreLocationService,
)
from .skills import SkillsMutationService, SkillsQueryService
from .skills.auto_adopt import SkillsAutoAdoptService
from .skills.marketplace import (
    MarketplaceCatalog,
    MarketplaceDocumentService,
    MarketplaceInstallService,
    MarketplaceQueryService,
)
from .skills.read_models import SkillsReadModelService
from .skills.source_fetch import SourceFetchService
from .skills.store import SkillStore
from .slash_commands import (
    SlashCommandMutationService,
    SlashCommandPathPolicy,
    SlashCommandPlanner,
    SlashCommandQueryService,
    SlashCommandReadModelService,
    SlashCommandStore,
    SlashCommandStorePaths,
    SlashCommandSyncStateStore,
    migrate_legacy_slash_commands,
    resolve_slash_targets,
)
from .slash_commands.auto_adopt import SlashCommandsAutoAdoptService


@dataclass(frozen=True)
class BackendContainer:
    paths: AppPaths
    projects: ProjectRegistry
    harness_kernel: HarnessKernelService
    support_store: HarnessSupportStore
    invalidation: InvalidationFanout
    skills_source_fetcher: SourceFetchService
    skills_store: SkillStore
    skills_read_models: SkillsReadModelService
    skills_queries: SkillsQueryService
    skills_mutations: SkillsMutationService
    asset_tag_store: AssetTagStore
    asset_tags: AssetTagService
    settings_queries: SettingsQueryService
    settings_mutations: SettingsMutationService
    slash_command_store: SlashCommandStore
    slash_command_sync_state: SlashCommandSyncStateStore
    slash_command_read_models: SlashCommandReadModelService
    slash_command_queries: SlashCommandQueryService
    slash_command_mutations: SlashCommandMutationService
    skills_marketplace_catalog: MarketplaceCatalog
    skills_marketplace_documents: MarketplaceDocumentService
    skills_marketplace_queries: MarketplaceQueryService
    skills_marketplace_installs: MarketplaceInstallService
    cli_marketplace_catalog: CliMarketplaceCatalog
    mcp_marketplace_catalog: McpMarketplaceCatalog
    mcp_store: McpServerStore
    mcp_read_models: McpReadModelService
    mcp_queries: McpQueryService
    mcp_mutations: McpMutationService
    hooks_store: HookStore
    hooks_read_models: HooksReadModelService
    hooks_queries: HooksQueryService
    hooks_mutations: HooksMutationService
    permissions_store: PermissionStore
    permissions_read_models: PermissionsReadModelService
    permissions_queries: PermissionsQueryService
    permissions_mutations: PermissionsMutationService
    scaffold_service: ScaffoldService
    agents_store: AgentStore
    agents_inventory: AgentInventoryService
    agents_mutations: AgentMutationService
    agents_audit: AgentAuditLog
    agents_reconcile: AgentReconcileService
    hermes_root: Path
    configs_queries: ConfigsQueryService
    configs_mutations: ConfigsMutationService
    mutation_audit: MutationAuditJournal
    bootstrap_planner: BootstrapPlanner
    bootstrap_applier: BootstrapApplier
    bootstrap_dismissal: BootstrapDismissalStore
    app_home: Path
    store_location: StoreLocationService
    _rebuild: Callable[[], "BackendContainer"] | None = None
    _owns_marketplace_catalog: bool = False

    def rebuild(self) -> "BackendContainer":
        if self._rebuild is None:
            raise RuntimeError("backend container cannot be rebuilt without a factory")
        return self._rebuild()


class StoreUnavailableError(ValueError):
    """The configured store folder is gone, for example on an unmounted drive."""

    def __init__(self, store_dir: Path) -> None:
        super().__init__(
            f"the configured store folder is missing: {store_dir}. Reconnect it, or run "
            "'ham store use <dir>' to choose another, or 'ham store reset' for the default."
        )


def store_is_missing(paths: AppPaths) -> bool:
    return paths.store_source == "config" and not paths.data_dir.is_dir()


def _migrate_legacy_layouts(
    data_dir: Path,
    skills_store_root: Path,
    agents_root: Path,
    *,
    lock_dir: Path | None = None,
) -> None:
    """Migrate old storage layouts into the new flat layout.

    Handles two old shapes:
      - pre-package: ``data_dir/shared`` → ``data_dir/skills``
      - package-layout: ``data_dir/packages/local/skills`` → ``data_dir/skills``
    and similarly for agents: ``data_dir/packages/local/agents`` → ``data_dir/agents``.
    Also moves legacy manifest files.
    """
    skills_store_root.mkdir(parents=True, exist_ok=True)
    agents_root.mkdir(parents=True, exist_ok=True)

    legacy_shared = data_dir / "shared"
    legacy_pkg_skills = data_dir / "packages" / "local" / "skills"
    legacy_manifest = data_dir / "manifest.json"
    legacy_pkg_manifest = data_dir / "packages" / "local" / "manifest.json"
    legacy_agents_dir = data_dir / "packages" / "local" / "agents"
    if not any(
        candidate.exists()
        for candidate in (
            legacy_shared,
            legacy_pkg_skills,
            legacy_manifest,
            legacy_pkg_manifest,
            legacy_agents_dir,
        )
    ):
        return

    lock_path = (lock_dir or data_dir) / ".migration.lock"
    with file_lock(lock_path):
        # Migrate skills from old shapes if the new directory looks empty
        skills_populated = any(skills_store_root.iterdir()) if skills_store_root.is_dir() else False
        if not skills_populated:
            for legacy_dir in (legacy_pkg_skills, legacy_shared):
                if legacy_dir.is_dir():
                    for item in legacy_dir.iterdir():
                        target = skills_store_root / item.name
                        if not target.exists():
                            shutil.move(str(item), str(target))
                    break  # Only migrate the first-populated legacy shape

            # Manifest migration
            if not (data_dir / "skills-manifest.json").exists():
                if legacy_pkg_manifest.is_file():
                    shutil.copy2(str(legacy_pkg_manifest), str(data_dir / "skills-manifest.json"))
                elif legacy_manifest.is_file():
                    shutil.copy2(str(legacy_manifest), str(data_dir / "skills-manifest.json"))

        # Agents migration
        agents_populated = any(agents_root.iterdir()) if agents_root.is_dir() else False
        if not agents_populated:
            if legacy_agents_dir.is_dir():
                for item in legacy_agents_dir.iterdir():
                    target = agents_root / item.name
                    if not target.exists():
                        shutil.move(str(item), str(target))


_ensure_default_gitignore = ensure_default_gitignore


def build_backend_container(
    env: dict[str, str] | None = None,
    *,
    marketplace_catalog: MarketplaceCatalog | None = None,
    mcp_marketplace_catalog: McpMarketplaceCatalog | None = None,
    cli_marketplace_catalog: CliMarketplaceCatalog | None = None,
    source_fetcher: SourceFetchService | None = None,
    mcp_availability_probe: McpAvailabilityProbe | None = None,
    allow_missing_store: bool = False,
) -> BackendContainer:
    active_env = dict(os.environ)
    if env is not None:
        active_env.update(env)

    paths = resolve_app_paths(active_env)
    store_missing = store_is_missing(paths)
    if store_missing and not allow_missing_store:
        raise StoreUnavailableError(paths.data_dir)
    app_home = resolve_context(active_env).home
    # Absolute paths persisted in ledgers/sync state count as "local" only when they
    # resolve under HOME, the process XDG roots, or these resolved base dirs; anything
    # else is a foreign machine's path and degrades to no-record on load. The *base*
    # dirs (not the harnessam subdirs) because harness files live in sibling
    # directories of the store ($XDG_CONFIG_HOME/opencode, ~/.claude, ...).
    portable_extra_roots = (
        paths.data_dir,
        paths.default_data_dir.parent,
        paths.config_dir.parent,
        paths.state_dir.parent,
    )
    
    if not store_missing:
        _migrate_legacy_layouts(
            paths.data_dir,
            paths.skills_store_root,
            paths.agents_root,
            lock_dir=paths.state_dir,
        )
        _ensure_default_gitignore(paths.data_dir)

    support_store = HarnessSupportStore(paths.settings_path)
    harness_kernel = HarnessKernelService.from_environment(active_env, support_store=support_store)
    invalidation = InvalidationFanout()
    mutation_audit = MutationAuditJournal(paths.mutation_audit_path)

    skills_store = SkillStore(
        paths.skills_store_root,
        manifest_path=paths.skills_store_manifest,
    )
    skills_read_models = SkillsReadModelService.from_kernel(store=skills_store, kernel=harness_kernel, data_dir=paths.data_dir)
    invalidation.register(skills_read_models)

    asset_tag_store = AssetTagStore(paths.asset_tags_path)
    asset_tags = AssetTagService(asset_tag_store)
    asset_archive = AssetArchiveStore(paths.asset_archive_path)

    active_source_fetcher = source_fetcher or SourceFetchService()
    skills_queries = SkillsQueryService(skills_read_models, active_source_fetcher, asset_tags=asset_tags, archive=asset_archive)
    skills_mutations = SkillsMutationService(skills_read_models, skills_queries, active_source_fetcher, asset_tags=asset_tags)
    auto_adopt_store = AutoAdoptStore(paths.settings_path)
    settings_queries = SettingsQueryService(harness_kernel, paths, auto_adopt_store)

    def auto_adopt_defaults(family: str) -> tuple[str, ...]:
        return auto_adopt_store.default_harnesses().get(family, ())
    slash_targets = resolve_slash_targets(harness_kernel)
    slash_command_store = SlashCommandStore(
        SlashCommandStorePaths(
            root=paths.slash_command_store_root,
            commands_dir=paths.slash_command_commands_dir,
        )
    )
    slash_command_sync_state = SlashCommandSyncStateStore(
        paths.slash_command_sync_state_path,
        home=app_home,
        extra_local_roots=portable_extra_roots,
    )
    slash_command_path_policy = SlashCommandPathPolicy()
    migrate_legacy_slash_commands(
        command_store=slash_command_store,
        sync_state_store=slash_command_sync_state,
        context=harness_kernel.context,
        targets=slash_targets,
        path_policy=slash_command_path_policy,
    )

    def resolve_slash_snapshot():
        # Re-resolved per call so toggling a harness in Settings takes effect at once.
        return resolve_slash_targets(harness_kernel)

    def resolve_all_slash_snapshot():
        return resolve_slash_targets(harness_kernel, include_disabled=True)

    slash_command_read_models = SlashCommandReadModelService(
        slash_command_store,
        slash_command_sync_state,
        resolve_slash_snapshot,
        slash_command_path_policy,
        asset_tags=asset_tags,
    )
    slash_command_queries = SlashCommandQueryService(slash_command_read_models, archive=asset_archive)
    slash_command_mutations = SlashCommandMutationService(
        slash_command_store,
        slash_command_sync_state,
        slash_command_queries,
        slash_command_read_models,
        SlashCommandPlanner(slash_command_path_policy),
        resolve_slash_snapshot,
        asset_tags=asset_tags,
        resolve_all_targets=resolve_all_slash_snapshot,
    )
    slash_auto_adopt = SlashCommandsAutoAdoptService(
        read_models=slash_command_read_models,
        mutations=slash_command_mutations,
        is_enabled=lambda: auto_adopt_store.is_enabled("slash_commands"),
        journal=mutation_audit,
        default_harnesses=lambda: auto_adopt_defaults("slash_commands"),
    )
    slash_command_queries.set_reconcile(slash_auto_adopt.reconcile)

    cache = MarketplaceCache.from_environment(active_env)
    skills_catalog = marketplace_catalog or MarketplaceCatalog.from_environment(
        active_env,
        cache=cache,
        warm_on_init=False,
    )
    skills_documents = MarketplaceDocumentService(active_source_fetcher, cache=cache)
    skills_marketplace_queries = MarketplaceQueryService(skills_read_models, skills_catalog, skills_documents)
    skills_marketplace_installs = MarketplaceInstallService(skills_catalog, skills_mutations)
    cli_catalog = cli_marketplace_catalog or CliMarketplaceCatalog.from_environment(
        active_env,
        cache=cache,
    )

    mcp_store = McpServerStore(paths.mcp_store_manifest)
    mcp_read_models = McpReadModelService.from_kernel(store=mcp_store, kernel=harness_kernel)
    invalidation.register(mcp_read_models)
    settings_mutations = SettingsMutationService(
        harness_kernel, support_store, invalidation, auto_adopt_store
    )

    mcp_catalog = mcp_marketplace_catalog or McpMarketplaceCatalog.from_environment(
        active_env,
        cache=cache,
    )
    mcp_enrichment = McpEnrichmentService(mcp_catalog)
    mcp_planner = McpAdoptionPlanner(mcp_read_models)
    mcp_availability_probe = mcp_availability_probe or McpAvailabilityProbe()
    mcp_availability_cache = {}
    mcp_queries = McpQueryService(
        mcp_read_models,
        planner=mcp_planner,
        enrichment=mcp_enrichment,
        marketplace_catalog=mcp_catalog,
        availability_probe=mcp_availability_probe,
        availability_cache=mcp_availability_cache,
        asset_tags=asset_tags,
        archive=asset_archive,
    )
    mcp_mutations = McpMutationService(
        store=mcp_store,
        read_models=mcp_read_models,
        planner=mcp_planner,
        marketplace_catalog=mcp_catalog,
        availability_probe=mcp_availability_probe,
        availability_cache=mcp_availability_cache,
        asset_tags=asset_tags,
        archive=asset_archive,
    )
    mcp_auto_adopt = McpAutoAdoptService(
        planner=mcp_planner,
        mutations=mcp_mutations,
        is_enabled=lambda: auto_adopt_store.is_enabled("mcp"),
        journal=mutation_audit,
        default_harnesses=lambda: auto_adopt_defaults("mcp"),
    )
    mcp_queries.set_reconcile(mcp_auto_adopt.reconcile)

    hooks_store = HookStore(paths.hooks_store_manifest)
    hooks_read_models = HooksReadModelService.from_kernel(store=hooks_store, kernel=harness_kernel)
    invalidation.register(hooks_read_models)
    hooks_queries = HooksQueryService(hooks_read_models, asset_tags=asset_tags)
    hooks_mutations = HooksMutationService(
        store=hooks_store,
        read_models=hooks_read_models,
        asset_tags=asset_tags,
    )
    hooks_auto_adopt = ObservedConfigAutoAdoptService(
        read_models=hooks_read_models,
        store=hooks_store,
        promote=hooks_mutations.promote_hook,
        family="hooks",
        is_enabled=lambda: auto_adopt_store.is_enabled("hooks"),
        journal=mutation_audit,
        default_harnesses=lambda: auto_adopt_defaults("hooks"),
        enable_default=lambda ref, harness: hooks_mutations.enable_hook(ref, harness),
    )
    hooks_queries.set_reconcile(hooks_auto_adopt.reconcile)

    permissions_store = PermissionStore(paths.permissions_store_manifest)
    permissions_read_models = PermissionsReadModelService.from_kernel(store=permissions_store, kernel=harness_kernel)
    invalidation.register(permissions_read_models)
    permissions_queries = PermissionsQueryService(permissions_read_models, asset_tags=asset_tags)
    permissions_mutations = PermissionsMutationService(
        store=permissions_store,
        read_models=permissions_read_models,
        asset_tags=asset_tags,
    )
    permissions_auto_adopt = ObservedConfigAutoAdoptService(
        read_models=permissions_read_models,
        store=permissions_store,
        promote=permissions_mutations.promote_permission,
        family="permissions",
        is_enabled=lambda: auto_adopt_store.is_enabled("permissions"),
        journal=mutation_audit,
        default_harnesses=lambda: auto_adopt_defaults("permissions"),
        enable_default=lambda ref, harness: permissions_mutations.enable_permission(ref, harness),
    )
    permissions_queries.set_reconcile(permissions_auto_adopt.reconcile)

    scaffold_service = ScaffoldService(paths)
    agent_bindings = AgentBindingLedger(
        paths.bindings_ledger_path,
        home=app_home,
        extra_local_roots=portable_extra_roots,
        store_root=paths.data_dir,
    )

    def resolve_agents_snapshot():
        # Re-resolved per call so toggling a harness in Settings takes effect at once.
        targets = resolve_agent_targets(harness_kernel)
        return targets, {
            target.id: AgentHarnessAdapter(target, paths.agents_root) for target in targets
        }

    def resolve_all_agents_snapshot():
        targets = resolve_agent_targets(harness_kernel, include_disabled=True)
        return targets, {
            target.id: AgentHarnessAdapter(target, paths.agents_root) for target in targets
        }

    def rebaseline_agent_bindings(slug: str) -> None:
        """After we write a store file, re-record the baseline for **live** bindings.

        A live binding is a symlink, so the harness is already reading what we just
        wrote; re-baselining keeps a later clobber classifiable as one-sided. Bindings
        that are already broken are deliberately left alone — re-baselining one would
        make an independent store edit look like "the store never moved" and turn a
        genuine two-sided conflict into an automatic adopt that discards this edit.

        Rendered harnesses (Codex) are excluded for the same reason inverted: a store
        write does not reach them at all, so their copy is now stale, not current.
        """
        store_path = agents_store.path_for(slug)
        if not store_path.is_file():
            return
        _targets, adapters = resolve_agents_snapshot()
        live = tuple(
            harness
            for harness, adapter in adapters.items()
            if not adapter.renders and adapter.is_enabled(slug)
        )
        agent_bindings.rebaseline(slug, live, hash_file(store_path))

    agents_store = AgentStore(paths.agents_root, rebaseline_agent_bindings)
    agents_audit = AgentAuditLog(paths.agents_audit_path)
    agents_reconcile = AgentReconcileService(
        store=agents_store,
        resolve=resolve_agents_snapshot,
        ledger=agent_bindings,
        audit=agents_audit,
        conflicts_root=paths.agents_conflicts_root,
        # Read per call, not captured: switching auto-adopt off in Settings must stop
        # the next reconcile, not the next restart.
        is_enabled=lambda: auto_adopt_store.is_enabled("agents"),
        lock_path=paths.agents_reconcile_lock_path,
        default_harnesses=lambda: auto_adopt_defaults("agents"),
    )
    agents_mutations = AgentMutationService(
        agents_store,
        resolve_agents_snapshot,
        agent_bindings,
        asset_tags=asset_tags,
        skills_queries=skills_queries,
        skills_mutations=skills_mutations,
        resolve_all=resolve_all_agents_snapshot,
        hermes_root=_hermes_root(harness_kernel.context),
        mcp_store=mcp_store,
        mcp_mutations=mcp_mutations,
        archive=asset_archive,
        reconcile_lock_path=paths.agents_reconcile_lock_path,
    )

    def _agent_refs_bound_to_mcp_server(name: str) -> tuple[str, ...]:
        agents, _issues = agents_store.scan()
        return tuple(
            agent.slug for agent in agents if any(binding.name == name for binding in agent.mcp_servers)
        )

    mcp_mutations.set_agent_bindings_lookup(_agent_refs_bound_to_mcp_server)


    skills_auto_adopt = SkillsAutoAdoptService(
        read_models=skills_read_models,
        mutations=skills_mutations,
        is_enabled=lambda: auto_adopt_store.is_enabled("skills"),
        journal=mutation_audit,
        lock_path=paths.state_dir / "auto-adopt.lock",
        default_harnesses=lambda: auto_adopt_defaults("skills"),
    )
    skills_queries.set_reconcile(skills_auto_adopt.reconcile)
    skills_queries.set_agent_attachments(lambda: skill_attachments(agents_store))
    skills_queries.set_agent_roster(lambda: agent_roster(agents_store))

    skills_tracker = MutationPathTracker(
        lambda: (
            (paths.skills_store_manifest, False),
            (paths.skills_store_root, False),
            (paths.asset_tags_path, False),
            (paths.asset_archive_path, False),
            *((adapter.managed_root, False) for adapter in skills_read_models.adapters),
        )
    )
    settings_tracker = MutationPathTracker(lambda: ((paths.settings_path, False),))
    slash_tracker = MutationPathTracker(
        lambda: (
            (paths.slash_command_store_root, True),
            (paths.asset_archive_path, False),
            *((target.output_dir, False) for target in resolve_slash_snapshot()),
        )
    )
    mcp_tracker = MutationPathTracker(
        lambda: (
            (paths.mcp_store_manifest, False),
            (paths.asset_archive_path, False),
            *(
                (config_path, False)
                for adapter in mcp_read_models.adapters
                for config_path in getattr(adapter, "_discovery_config_paths", (adapter.config_path,))
            ),
        )
    )
    hooks_tracker = MutationPathTracker(
        lambda: (
            (paths.hooks_store_manifest, False),
            (paths.asset_archive_path, False),
            *((adapter.config_path, False) for adapter in hooks_read_models.adapters),
        )
    )
    permissions_tracker = MutationPathTracker(
        lambda: (
            (paths.permissions_store_manifest, False),
            (default_policy_path(paths.permissions_store_manifest), False),
            (paths.asset_archive_path, False),
            (paths.asset_tags_path, False),
            *((adapter.config_path, False) for adapter in permissions_read_models.adapters),
        )
    )
    agents_tracker = MutationPathTracker(
        lambda: (
            (paths.agents_root, True),
            (paths.bindings_ledger_path, False),
            (paths.asset_archive_path, False),
            *((target.output_dir, False) for target in resolve_agents_snapshot()[0]),
        )
    )
    scaffold_tracker = MutationPathTracker(
        lambda: (
            (paths.skills_store_root, True),
            (paths.agents_root, False),
            (paths.data_dir / "mcp" / "scaffolded", True),
            (paths.data_dir / "hooks" / "scaffolded", True),
        )
    )

    audited_skills_mutations = AuditedMutationService(
        skills_mutations,
        family="skills",
        journal=mutation_audit,
        path_tracker=skills_tracker,
    )
    audited_skills_marketplace_installs = AuditedMutationService(
        skills_marketplace_installs,
        family="skills",
        methods={"install_skill"},
        journal=mutation_audit,
        path_tracker=skills_tracker,
    )
    audited_settings_mutations = AuditedMutationService(
        settings_mutations,
        family="settings",
        journal=mutation_audit,
        path_tracker=settings_tracker,
    )
    audited_slash_mutations = AuditedMutationService(
        slash_command_mutations,
        family="slash_commands",
        journal=mutation_audit,
        path_tracker=slash_tracker,
    )
    audited_mcp_mutations = AuditedMutationService(
        mcp_mutations,
        family="mcp",
        journal=mutation_audit,
        path_tracker=mcp_tracker,
    )
    audited_hooks_mutations = AuditedMutationService(
        hooks_mutations,
        family="hooks",
        journal=mutation_audit,
        path_tracker=hooks_tracker,
    )
    audited_permissions_mutations = AuditedMutationService(
        permissions_mutations,
        family="permissions",
        journal=mutation_audit,
        path_tracker=permissions_tracker,
    )
    audited_agents_store = AuditedMutationService(
        agents_store,
        family="agents",
        methods={"create", "update"},
        journal=mutation_audit,
        path_tracker=agents_tracker,
    )
    audited_agents_mutations = AuditedMutationService(
        agents_mutations,
        family="agents",
        journal=mutation_audit,
        path_tracker=agents_tracker,
    )
    audited_agents_reconcile = AuditedMutationService(
        agents_reconcile,
        family="agents",
        methods={"reconcile"},
        journal=mutation_audit,
        path_tracker=agents_tracker,
        record_noop=False,
    )
    agents_inventory = AgentInventoryService(
        agents_store,
        resolve_agents_snapshot,
        agent_bindings,
        audited_agents_reconcile.reconcile,
        asset_tags=asset_tags,
        skills_queries=skills_queries,
        archive=asset_archive,
    )
    configs_store = ConfigStore(paths.configs_dir / "manifest.json")
    configs_service = ConfigsService(
        configs_store,
        harness_kernel,
        asset_tags,
        ConfigSyncStateStore(paths.state_dir / "configs-sync.json"),
    )
    configs_queries = ConfigsQueryService(configs_service)
    configs_mutations_raw = ConfigsMutationService(configs_service)
    configs_tracker = MutationPathTracker(
        lambda: (
            (paths.configs_dir, True),
            *(
                (binding.profile.resolve_config_path(harness_kernel.context), False)
                for binding in harness_kernel.bindings_for_family("configs")
            ),
            *(
                (resolver(harness_kernel.context), False)
                for binding in harness_kernel.bindings_for_family("configs")
                if isinstance(binding.profile, ConfigSubtreeBindingProfile)
                for _, resolver in binding.profile.companion_documents
            ),
        )
    )
    audited_configs_mutations = AuditedMutationService(
        configs_mutations_raw,
        family="configs",
        journal=mutation_audit,
        path_tracker=configs_tracker,
    )
    audited_scaffold = AuditedMutationService(
        scaffold_service,
        family="scaffold",
        methods={"scaffold_asset"},
        journal=mutation_audit,
        path_tracker=scaffold_tracker,
    )

    bootstrap_planner = BootstrapPlanner(
        skills_store=skills_store,
        skills_read_models=skills_read_models,
        agents_store=audited_agents_store,
        agents_ledger=agent_bindings,
        agents_mutations=audited_agents_mutations,
        slash_command_store=slash_command_store,
        slash_command_sync_state=slash_command_sync_state,
        slash_command_mutations=audited_slash_mutations,
        harness_kernel=harness_kernel,
        mcp_store=mcp_store,
        mcp_read_models=mcp_read_models,
        hooks_store=hooks_store,
        hooks_read_models=hooks_read_models,
        permissions_store=permissions_store,
        permissions_read_models=permissions_read_models,
    )
    bootstrap_applier = BootstrapApplier(
        skills_store=skills_store,
        skills_read_models=skills_read_models,
        skills_mutations=audited_skills_mutations,
        agents_store=audited_agents_store,
        agents_mutations=audited_agents_mutations,
        slash_command_store=slash_command_store,
        slash_command_sync_state=slash_command_sync_state,
        slash_command_mutations=audited_slash_mutations,
        harness_kernel=harness_kernel,
        mutation_audit=mutation_audit,
        mcp_store=mcp_store,
        mcp_read_models=mcp_read_models,
        mcp_mutations=audited_mcp_mutations,
        hooks_store=hooks_store,
        hooks_read_models=hooks_read_models,
        hooks_mutations=audited_hooks_mutations,
        permissions_store=permissions_store,
        permissions_read_models=permissions_read_models,
        permissions_mutations=audited_permissions_mutations,
    )
    bootstrap_dismissal = BootstrapDismissalStore(paths.state_dir)
    store_location = StoreLocationService(
        paths=paths,
        harness_kernel=harness_kernel,
        mutation_audit=mutation_audit,
        app_home=app_home,
    )

    def _rebuild_container() -> BackendContainer:
        return build_backend_container(
            env,
            marketplace_catalog=marketplace_catalog,
            mcp_marketplace_catalog=mcp_marketplace_catalog,
            cli_marketplace_catalog=cli_marketplace_catalog,
            source_fetcher=source_fetcher,
            mcp_availability_probe=mcp_availability_probe,
        )

    return BackendContainer(
        projects=ProjectRegistry(registry_path(paths.state_dir, paths.data_dir, paths.default_data_dir)),
        paths=paths,
        harness_kernel=harness_kernel,
        support_store=support_store,
        invalidation=invalidation,
        skills_source_fetcher=active_source_fetcher,
        skills_store=skills_store,
        skills_read_models=skills_read_models,
        skills_queries=skills_queries,
        skills_mutations=audited_skills_mutations,
        asset_tag_store=asset_tag_store,
        asset_tags=asset_tags,
        settings_queries=settings_queries,
        settings_mutations=audited_settings_mutations,
        slash_command_store=slash_command_store,
        slash_command_sync_state=slash_command_sync_state,
        slash_command_read_models=slash_command_read_models,
        slash_command_queries=slash_command_queries,
        slash_command_mutations=audited_slash_mutations,
        skills_marketplace_catalog=skills_catalog,
        skills_marketplace_documents=skills_documents,
        skills_marketplace_queries=skills_marketplace_queries,
        skills_marketplace_installs=audited_skills_marketplace_installs,
        cli_marketplace_catalog=cli_catalog,
        mcp_marketplace_catalog=mcp_catalog,
        mcp_store=mcp_store,
        mcp_read_models=mcp_read_models,
        mcp_queries=mcp_queries,
        mcp_mutations=audited_mcp_mutations,
        hooks_store=hooks_store,
        hooks_read_models=hooks_read_models,
        hooks_queries=hooks_queries,
        hooks_mutations=audited_hooks_mutations,
        permissions_store=permissions_store,
        permissions_read_models=permissions_read_models,
        permissions_queries=permissions_queries,
        permissions_mutations=audited_permissions_mutations,
        scaffold_service=audited_scaffold,
        agents_store=audited_agents_store,
        agents_inventory=agents_inventory,
        agents_mutations=audited_agents_mutations,
        agents_audit=agents_audit,
        agents_reconcile=audited_agents_reconcile,
        hermes_root=_hermes_root(harness_kernel.context),
        configs_queries=configs_queries,
        configs_mutations=audited_configs_mutations,
        mutation_audit=mutation_audit,
        bootstrap_planner=bootstrap_planner,
        bootstrap_applier=bootstrap_applier,
        bootstrap_dismissal=bootstrap_dismissal,
        app_home=app_home,
        store_location=store_location,
        _rebuild=_rebuild_container,
        _owns_marketplace_catalog=marketplace_catalog is None,
    )
