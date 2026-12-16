from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from harness_asset_manager.application.agents.adapters import (
    _has_marker,
    render_codex_agent,
)
from harness_asset_manager.application.agents.ledger import AgentBindingLedger
from harness_asset_manager.application.agents.mutations import AgentMutationService
from harness_asset_manager.application.agents.store import AgentStore
from harness_asset_manager.application.agents.targets import (
    _is_installed as _is_agent_installed,
)
from harness_asset_manager.application.drift import classify_drift
from harness_asset_manager.application.hooks.read_models import HooksReadModelService
from harness_asset_manager.application.hooks.store import HookStore
from harness_asset_manager.application.mcp.read_models import McpReadModelService
from harness_asset_manager.application.mcp.store import McpServerStore
from harness_asset_manager.application.permissions.read_models import (
    PermissionsReadModelService,
)
from harness_asset_manager.application.permissions.store import PermissionStore
from harness_asset_manager.application.skills.adapters import MaterializedSkillsAdapter
from harness_asset_manager.application.skills.manifest import load_skill_store_manifest
from harness_asset_manager.application.skills.read_models import SkillsReadModelService
from harness_asset_manager.application.skills.store import SkillStore
from harness_asset_manager.application.slash_commands.codecs import render_slash_command
from harness_asset_manager.application.slash_commands.mutations import (
    SlashCommandMutationService,
)
from harness_asset_manager.application.slash_commands.store import SlashCommandStore
from harness_asset_manager.application.slash_commands.sync_state import (
    SlashCommandSyncStateStore,
)
from harness_asset_manager.application.slash_commands.targets import (
    _is_detected as _is_slash_detected,
)
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness import HarnessKernelService
from harness_asset_manager.harness.binding_targets import BindingTarget
from harness_asset_manager.harness.contracts import (
    AgentFileBindingProfile,
    CommandFileBindingProfile,
)
from harness_asset_manager.hashing import hash_file, hash_text

from .models import BootstrapAction, BootstrapPlan

if TYPE_CHECKING:
    from harness_asset_manager.application import BackendContainer


def _safe_hash(path: Path) -> str | None:
    try:
        if path.is_file():
            return hash_file(path)
    except (OSError, ValueError):
        pass
    return None


def _safe_hash_text(payload: str) -> str | None:
    try:
        return hash_text(payload)
    except Exception:
        return None


def _is_agent_harness_installed(kernel: HarnessKernelService, harness: str) -> bool:
    definition = kernel.definition(harness)
    if definition is None:
        return False
    binding = kernel.binding_for(harness, "agents")
    if not isinstance(binding, AgentFileBindingProfile):
        return False
    return _is_agent_installed(kernel, definition, binding)


def _is_slash_harness_installed(kernel: HarnessKernelService, harness: str) -> bool:
    definition = kernel.definition(harness)
    if definition is None:
        return False
    binding = kernel.binding_for(harness, "slash_commands")
    if not isinstance(binding, CommandFileBindingProfile):
        return False
    return _is_slash_detected(kernel, definition, binding)


def _resolved_key(path: Path) -> str:
    """Identity for comparing a link's destination to a store package."""
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def _links_to(adapter, store_key: str, cache: dict[Path, dict[str, list[Path]]]) -> list[Path]:
    """Symlinks under *adapter*'s managed root that resolve to *store_key*.

    Each managed root is walked once and memoised in *cache*; the index is keyed by
    resolved destination so a package lookup is a dict hit rather than another walk.

    Only symlinks are indexed, which is what makes the caller's cleanup safe: a native
    harness-owned skill is a real directory and can never appear here.
    """
    if adapter is None:
        return []
    try:
        status = adapter.status()
        if not status.installed:
            return []
        managed_root = status.managed_root
    except OSError:
        return []

    index = cache.get(managed_root)
    if index is None:
        index = {}
        try:
            if managed_root.exists():
                for candidate in managed_root.rglob("*"):
                    if not candidate.is_symlink():
                        continue
                    try:
                        index.setdefault(str(candidate.resolve()), []).append(candidate)
                    except OSError:
                        continue
        except OSError:
            pass
        cache[managed_root] = index
    return index.get(store_key, [])


class BootstrapPlanner:
    """Computes the new-device bootstrap plan pure with respect to mutation.

    Reads the synced store intent and stats the filesystem on THIS device to derive
    the exact set of link, skip, and conflict actions. Writes nothing.
    """

    def __init__(
        self,
        *,
        skills_store: SkillStore,
        skills_read_models: SkillsReadModelService,
        agents_store: AgentStore,
        agents_ledger: AgentBindingLedger,
        agents_mutations: AgentMutationService,
        slash_command_store: SlashCommandStore,
        slash_command_sync_state: SlashCommandSyncStateStore,
        slash_command_mutations: SlashCommandMutationService,
        harness_kernel: HarnessKernelService,
        mcp_store: McpServerStore | None = None,
        mcp_read_models: McpReadModelService | None = None,
        hooks_store: HookStore | None = None,
        hooks_read_models: HooksReadModelService | None = None,
        permissions_store: PermissionStore | None = None,
        permissions_read_models: PermissionsReadModelService | None = None,
    ) -> None:
        self.skills_store = skills_store
        self.skills_read_models = skills_read_models
        self.agents_store = agents_store
        self.agents_ledger = agents_ledger
        self.agents_mutations = agents_mutations
        self.slash_command_store = slash_command_store
        self.slash_command_sync_state = slash_command_sync_state
        self.slash_command_mutations = slash_command_mutations
        self.harness_kernel = harness_kernel
        self.mcp_store = mcp_store
        self.mcp_read_models = mcp_read_models
        self.hooks_store = hooks_store
        self.hooks_read_models = hooks_read_models
        self.permissions_store = permissions_store
        self.permissions_read_models = permissions_read_models

    @classmethod
    def from_container(cls, container: "BackendContainer") -> "BootstrapPlanner":
        return cls(
            skills_store=container.skills_store,
            skills_read_models=container.skills_read_models,
            agents_store=container.agents_store,
            agents_ledger=getattr(container.agents_mutations, "ledger", None)
            or AgentBindingLedger(
                container.paths.bindings_ledger_path,
                home=container.app_home,
                extra_local_roots=(
                    container.paths.data_dir,
                    container.paths.default_data_dir.parent,
                    container.paths.config_dir.parent,
                    container.paths.state_dir.parent,
                ),
                store_root=container.paths.data_dir,
            ),
            agents_mutations=container.agents_mutations,
            slash_command_store=container.slash_command_store,
            slash_command_sync_state=container.slash_command_sync_state,
            slash_command_mutations=container.slash_command_mutations,
            harness_kernel=container.harness_kernel,
            mcp_store=container.mcp_store,
            mcp_read_models=container.mcp_read_models,
            hooks_store=container.hooks_store,
            hooks_read_models=container.hooks_read_models,
            permissions_store=container.permissions_store,
            permissions_read_models=container.permissions_read_models,
        )

    def plan(self) -> BootstrapPlan:
        actions: list[BootstrapAction] = []
        actions.extend(self._plan_skills())
        actions.extend(self._plan_agents())
        actions.extend(self._plan_slash_commands())
        actions.extend(self._plan_mcp())
        actions.extend(self._plan_hooks())
        actions.extend(self._plan_permissions())
        sorted_actions = tuple(
            sorted(actions, key=lambda a: (a.family, a.ref, a.harness))
        )
        return BootstrapPlan(actions=sorted_actions)

    def _skill_binding_values(
        self,
        entry,
        store_key: str,
        enabled_harnesses: set[str],
        link_index: dict[Path, dict[str, list[Path]]],
    ) -> list[str]:
        """Recorded intent for *entry*, plus any harness that is live-bound to it today.

        ``enabledHarnesses`` is the portable record, but it only covers bindings made
        since HAM started writing it. Bindings created by older versions are real and
        live yet absent from the manifest, so planning from the manifest alone leaves
        them unnormalised forever — invisible to the very pass meant to tidy them.

        Observing the filesystem closes that: a symlink under a harness's managed root
        that resolves to this package *is* an enabled binding, whatever the manifest
        says. Observation only ever adds a harness, never drops recorded intent, so a
        recorded-but-unlinked binding is still planned as a ``link``.
        """
        recorded = list(entry.enabled_harnesses)
        seen = {BindingTarget.parse(value).harness for value in recorded}
        observed = []
        for harness in sorted(enabled_harnesses - seen):
            adapter = self.skills_read_models.find_adapter(harness)
            if _links_to(adapter, store_key, link_index):
                observed.append(harness)
        return [*recorded, *observed]

    def _plan_skills(self) -> list[BootstrapAction]:
        actions: list[BootstrapAction] = []
        try:
            manifest = load_skill_store_manifest(self.skills_store.manifest_path)
        except Exception:
            return []

        enabled_harnesses_in_settings = set(self.skills_read_models.enabled_harnesses())
        # One walk per managed root, shared by every package. Scanning inside the
        # per-(package, harness) loop re-read the same trees once per manifest entry.
        link_index: dict[Path, dict[str, list[Path]]] = {}

        for entry in manifest.entries:
            ref = f"shared:{entry.package_dir}"
            display_name = entry.declared_name or entry.package_dir
            store_pkg = self.skills_store.root / entry.package_dir
            store_key = _resolved_key(store_pkg)

            for binding_value in self._skill_binding_values(
                entry, store_key, enabled_harnesses_in_settings, link_index
            ):
                binding = BindingTarget.parse(binding_value)
                harness = binding.harness

                adapter = self.skills_read_models.find_adapter(str(binding))

                # A scoped record is actionable when that profile exists locally;
                # otherwise retain the recorded target as a pathless proposal for
                # the profile-creation flow. The manifest remains the source of
                # intent, while the filesystem remains the source of liveness.
                if binding.scope is not None and adapter is None:
                    actions.append(
                        BootstrapAction(
                            family="skills",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            binding_target=str(binding),
                            action="skip",
                            target=None,
                            reason="harness-scope-missing",
                            detail=f"Harness '{harness}' profile '{binding.scope}' is missing on this device; create it to bind this skill",
                        )
                    )
                    continue
                if binding.scope is not None:
                    try:
                        scoped_root = adapter._scoped_binding_root(binding.scope)  # type: ignore[attr-defined]
                        if not scoped_root.is_dir():
                            raise OSError(f"profile root does not exist: {scoped_root}")
                        target = adapter._binding_path(  # type: ignore[attr-defined]
                            entry.package_dir, scope=binding.scope
                        )
                    except (MutationError, OSError, ValueError) as error:
                        actions.append(
                            BootstrapAction(
                                family="skills",
                                ref=ref,
                                display_name=display_name,
                                harness=harness,
                                binding_target=str(binding),
                                action="skip",
                                target=None,
                                reason="harness-scope-missing",
                                detail=f"Harness '{harness}' profile '{binding.scope}' is missing on this device: {error}",
                            )
                        )
                        continue
                else:
                    target = None

                # Fallback target path if adapter cannot resolve
                default_target = (
                    self.harness_kernel.context.home / f".{harness}" / "skills" / entry.package_dir
                )
                if target is None and adapter is not None:
                    try:
                        # The CANONICAL placement, deliberately not `_binding_path`.
                        # `_binding_path` returns an existing link in whatever category
                        # it already occupies, which keeps legacy layouts readable — the
                        # right answer for reads, the wrong one here. Bootstrap is the
                        # pass that tidies placement, so it aims at the canonical target
                        # and lets an off-category link become a `legacy_target`, turning
                        # the action into `relink` instead of a no-op `skip`.
                        target = adapter._default_binding_path(entry.package_dir)
                    except Exception:
                        target = default_target
                elif target is None:
                    target = default_target

                # 1. Harness not installed on this device
                if adapter is None or not adapter.status().installed:
                    actions.append(
                        BootstrapAction(
                            family="skills",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            binding_target=str(binding),
                            action="skip",
                            target=target,
                            reason="harness-not-installed",
                            detail=f"Harness '{harness}' is not installed on this device",
                        )
                    )
                    continue

                # 2. Harness support disabled in settings
                if harness not in enabled_harnesses_in_settings:
                    actions.append(
                        BootstrapAction(
                            family="skills",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            binding_target=str(binding),
                            action="skip",
                            target=target,
                            reason="harness-support-disabled",
                            detail=f"Support for harness '{harness}' is disabled in settings",
                        )
                    )
                    continue

                # 3. Store no longer holds the asset
                if not store_pkg.exists() or not store_pkg.is_dir():
                    actions.append(
                        BootstrapAction(
                            family="skills",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            binding_target=str(binding),
                            action="skip",
                            target=target,
                            reason="asset-missing-from-store",
                            detail=f"Skill package '{entry.package_dir}' is missing from store",
                        )
                    )
                    continue

                if isinstance(adapter, MaterializedSkillsAdapter) and adapter.is_current_copy(store_pkg, scope=binding.scope):
                    actions.append(BootstrapAction(
                        family="skills", ref=ref, display_name=display_name, harness=harness,
                        binding_target=str(binding), action="skip", target=target,
                        reason="already-linked", detail=f"Target {target} already holds the managed copy",
                    ))
                    continue

                legacy_targets = [
                    p
                    for p in _links_to(adapter, store_key, link_index)
                    if p != target
                ]

                # 4. Target already the correct binding
                if target.is_symlink():
                    try:
                        if target.resolve() == store_pkg.resolve():
                            if legacy_targets:
                                actions.append(
                                    BootstrapAction(
                                        family="skills",
                                        ref=ref,
                                        display_name=display_name,
                                        harness=harness,
                                        binding_target=str(binding),
                                        action="relink",
                                        target=target,
                                        legacy_targets=legacy_targets,
                                        reason="legacy-bindings-present",
                                        detail=f"Target {target} is correct, but legacy bindings remain and will be removed",
                                    )
                                )
                            else:
                                actions.append(
                                    BootstrapAction(
                                        family="skills",
                                        ref=ref,
                                        display_name=display_name,
                                        harness=harness,
                                        binding_target=str(binding),
                                        action="skip",
                                        target=target,
                                        reason="already-linked",
                                        detail=f"Target {target} is already bound to store asset",
                                    )
                                )
                            continue
                    except OSError:
                        pass

                # 5. Target exists, foreign content
                if target.exists() or target.is_symlink():
                    drift = classify_drift(
                        baseline_sha256=None,
                        harness_sha256=None,
                        store_sha256=None,
                    )
                    actions.append(
                        BootstrapAction(
                            family="skills",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            binding_target=str(binding),
                            action="conflict",
                            target=target,
                            reason="target-occupied",
                            detail=f"Target {target} is occupied ({drift})",
                        )
                    )
                    continue

                # 6. Otherwise
                if not legacy_targets:
                    actions.append(
                        BootstrapAction(
                            family="skills",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            binding_target=str(binding),
                            action="link",
                            target=target,
                        )
                    )
                else:
                    actions.append(
                        BootstrapAction(
                            family="skills",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            binding_target=str(binding),
                            action="relink",
                            target=target,
                            legacy_targets=legacy_targets,
                            reason="missing-binding",
                            detail=f"Target {target} is missing and will be created",
                        )
                    )

        return actions

    def _plan_agents(self) -> list[BootstrapAction]:
        actions: list[BootstrapAction] = []
        if not self.agents_ledger.path.is_file():
            return []

        try:
            raw_payload = json.loads(self.agents_ledger.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

        if not isinstance(raw_payload, dict):
            return []
        raw_agents: Any = raw_payload.get("agents")
        if not isinstance(raw_agents, dict):
            return []

        parsed_state = self.agents_ledger.load()
        targets = self.agents_mutations.targets
        target_by_id = {t.id: t for t in targets}
        adapters = self.agents_mutations.adapters

        for slug, harness_dict in raw_agents.items():
            if not isinstance(slug, str) or not isinstance(harness_dict, dict):
                continue

            agent = self.agents_store.get(slug)
            display_name = agent.name if agent is not None else slug

            for harness in harness_dict:
                if not isinstance(harness, str):
                    continue

                target_meta = target_by_id.get(harness)
                adapter = adapters.get(harness)

                default_target = (
                    self.harness_kernel.context.home / f".{harness}" / "agents" / f"{slug}.md"
                )
                if adapter is not None:
                    target = adapter.binding_path(slug)
                else:
                    target = default_target

                is_installed = _is_agent_harness_installed(self.harness_kernel, harness)
                is_support_enabled = self.harness_kernel.support_store.load().is_enabled(harness)

                # 1. Harness not installed on this device
                if not is_installed:
                    actions.append(
                        BootstrapAction(
                            family="agents",
                            ref=slug,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="harness-not-installed",
                            detail=f"Harness '{harness}' is not installed on this device",
                        )
                    )
                    continue

                # 2. Harness support disabled in settings
                if not is_support_enabled:
                    actions.append(
                        BootstrapAction(
                            family="agents",
                            ref=slug,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="harness-support-disabled",
                            detail=f"Support for harness '{harness}' is disabled in settings",
                        )
                    )
                    continue

                # 3. Store no longer holds the asset (or record dropped due to legacy absolute path)
                record = parsed_state.get(slug, {}).get(harness)
                if record is None or agent is None or not agent.path.is_file():
                    actions.append(
                        BootstrapAction(
                            family="agents",
                            ref=slug,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="asset-missing-from-store",
                            detail=f"Asset '{slug}' is missing from store or has unresolvable path",
                        )
                    )
                    continue

                materialized = adapter is not None and adapter.materialized
                if materialized and adapter is not None and adapter.is_current_fx_profile(agent):
                    actions.append(BootstrapAction(
                        family="agents", ref=slug, display_name=display_name, harness=harness,
                        action="skip", target=target, reason="already-linked",
                        detail=f"Agent '{slug}' is already rendered at {target}",
                    ))
                    continue
                renders = adapter.renders if adapter is not None and not materialized else False

                # 4. Target already the correct binding
                if renders:
                    rendered_content = render_codex_agent(agent)
                    rendered_hash = _safe_hash_text(rendered_content)
                    target_hash = _safe_hash(target)
                    if target.is_file() and _has_marker(target) and target_hash == rendered_hash:
                        actions.append(
                            BootstrapAction(
                                family="agents",
                                ref=slug,
                                display_name=display_name,
                                harness=harness,
                                action="skip",
                                target=target,
                                reason="already-linked",
                                detail=f"Agent '{slug}' is already rendered at {target}",
                            )
                        )
                        continue
                elif not materialized:
                    if target.is_symlink():
                        try:
                            if target.resolve() == agent.path.resolve():
                                actions.append(
                                    BootstrapAction(
                                        family="agents",
                                        ref=slug,
                                        display_name=display_name,
                                        harness=harness,
                                        action="skip",
                                        target=target,
                                        reason="already-linked",
                                        detail=f"Agent '{slug}' is already linked at {target}",
                                    )
                                )
                                continue
                        except OSError:
                            pass

                # 5. Target exists, foreign content
                if target.exists() or target.is_symlink() or (materialized and adapter is not None and adapter.occupied(slug)):
                    if renders:
                        store_sha = _safe_hash_text(render_codex_agent(agent))
                        baseline_sha = record.rendered_sha256
                    else:
                        store_sha = _safe_hash(agent.path)
                        baseline_sha = record.store_sha256
                    harness_sha = _safe_hash(target)
                    drift = classify_drift(
                        baseline_sha256=baseline_sha,
                        harness_sha256=harness_sha,
                        store_sha256=store_sha,
                    )
                    actions.append(
                        BootstrapAction(
                            family="agents",
                            ref=slug,
                            display_name=display_name,
                            harness=harness,
                            action="conflict",
                            target=target,
                            reason="target-occupied",
                            detail=f"Target {target} is occupied ({drift})",
                        )
                    )
                    continue

                # 6. Otherwise
                actions.append(
                    BootstrapAction(
                        family="agents",
                        ref=slug,
                        display_name=display_name,
                        harness=harness,
                        action="link",
                        target=target,
                    )
                )

        return actions

    def _plan_slash_commands(self) -> list[BootstrapAction]:
        actions: list[BootstrapAction] = []
        if not self.slash_command_sync_state.path.is_file():
            return []

        try:
            raw_payload = json.loads(self.slash_command_sync_state.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

        if not isinstance(raw_payload, dict):
            return []
        raw_commands: Any = raw_payload.get("commands", raw_payload)
        if not isinstance(raw_commands, dict):
            return []

        parsed_state = self.slash_command_sync_state.load()
        all_targets = self.slash_command_mutations.resolve_targets()
        target_by_id = {t.id: t for t in all_targets}

        for name, target_dict in raw_commands.items():
            if not isinstance(name, str) or not isinstance(target_dict, dict):
                continue

            command = self.slash_command_store.get_command(name)
            display_name = name

            for target_id in target_dict:
                if not isinstance(target_id, str):
                    continue

                binding = self.harness_kernel.binding_for(target_id, "slash_commands")
                render_format = (
                    binding.render_format
                    if isinstance(binding, CommandFileBindingProfile)
                    else "frontmatter_markdown"
                )

                slash_target = target_by_id.get(target_id)
                default_target = (
                    self.harness_kernel.context.home / f".{target_id}" / "commands" / f"{name}.md"
                )
                if slash_target is not None:
                    target = self.slash_command_mutations.path_policy.output_path(slash_target, name)
                elif isinstance(binding, CommandFileBindingProfile):
                    target = binding.resolve_output_dir(self.harness_kernel.context) / f"{name}.md"
                else:
                    target = default_target

                is_installed = _is_slash_harness_installed(self.harness_kernel, target_id)
                is_support_enabled = self.harness_kernel.support_store.load().is_enabled(target_id)

                # 1. Harness not installed on this device
                if not is_installed:
                    actions.append(
                        BootstrapAction(
                            family="slash_commands",
                            ref=name,
                            display_name=display_name,
                            harness=target_id,
                            action="skip",
                            target=target,
                            reason="harness-not-installed",
                            detail=f"Harness '{target_id}' is not installed on this device",
                        )
                    )
                    continue

                # 2. Harness support disabled in settings
                if not is_support_enabled:
                    actions.append(
                        BootstrapAction(
                            family="slash_commands",
                            ref=name,
                            display_name=display_name,
                            harness=target_id,
                            action="skip",
                            target=target,
                            reason="harness-support-disabled",
                            detail=f"Support for harness '{target_id}' is disabled in settings",
                        )
                    )
                    continue

                # 3. Store no longer holds the asset (or record dropped due to legacy path)
                record = parsed_state.get(name, {}).get(target_id)
                if record is None or command is None:
                    actions.append(
                        BootstrapAction(
                            family="slash_commands",
                            ref=name,
                            display_name=display_name,
                            harness=target_id,
                            action="skip",
                            target=target,
                            reason="asset-missing-from-store",
                            detail=f"Slash command '{name}' is missing from store or has unresolvable path",
                        )
                    )
                    continue

                # Rendered content for target
                rendered = render_slash_command(command, render_format)
                rendered_hash = _safe_hash_text(rendered)
                target_hash = _safe_hash(target)

                # 4. Target already the correct binding
                if target.is_file() and target_hash == rendered_hash:
                    actions.append(
                        BootstrapAction(
                            family="slash_commands",
                            ref=name,
                            display_name=display_name,
                            harness=target_id,
                            action="skip",
                            target=target,
                            reason="already-linked",
                            detail=f"Slash command '{name}' is already synced at {target}",
                        )
                    )
                    continue

                # 5. Target exists, foreign content
                if target.exists() or target.is_symlink():
                    drift = classify_drift(
                        baseline_sha256=record.content_hash,
                        harness_sha256=target_hash,
                        store_sha256=rendered_hash,
                    )
                    actions.append(
                        BootstrapAction(
                            family="slash_commands",
                            ref=name,
                            display_name=display_name,
                            harness=target_id,
                            action="conflict",
                            target=target,
                            reason="target-occupied",
                            detail=f"Target {target} is occupied ({drift})",
                        )
                    )
                    continue

                # 6. Otherwise
                actions.append(
                    BootstrapAction(
                        family="slash_commands",
                        ref=name,
                        display_name=display_name,
                        harness=target_id,
                        action="link",
                        target=target,
                    )
                )

        return actions

    def _plan_mcp(self) -> list[BootstrapAction]:
        actions: list[BootstrapAction] = []
        if self.mcp_store is None or self.mcp_read_models is None:
            return []
        try:
            specs = self.mcp_store.list_managed()
        except Exception:
            return []

        enabled_harnesses_in_settings = set(self.mcp_read_models.enabled_harnesses())

        for spec in specs:
            ref = spec.name
            display_name = spec.display_name or spec.name

            for harness in spec.enabled_harnesses:
                adapter = self.mcp_read_models.find_adapter(harness)
                default_target = (
                    self.harness_kernel.context.home / f".{harness}.json"
                )
                target = adapter.config_path if adapter is not None else default_target

                # 1. Harness not installed on this device
                if adapter is None or not adapter.status().installed:
                    actions.append(
                        BootstrapAction(
                            family="mcp",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="harness-not-installed",
                            detail=f"Harness '{harness}' is not installed on this device",
                        )
                    )
                    continue

                # 2. Harness support disabled in settings
                if harness not in enabled_harnesses_in_settings:
                    actions.append(
                        BootstrapAction(
                            family="mcp",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="harness-support-disabled",
                            detail=f"Support for harness '{harness}' is disabled in settings",
                        )
                    )
                    continue

                # 3. Store no longer holds the asset
                if self.mcp_store.get_managed(spec.name) is None:
                    actions.append(
                        BootstrapAction(
                            family="mcp",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="asset-missing-from-store",
                            detail=f"MCP server '{spec.name}' is missing from store",
                        )
                    )
                    continue

                # 4. Key-level inspection inside shared config file
                try:
                    scan = adapter.scan((spec,))
                except Exception as error:
                    actions.append(
                        BootstrapAction(
                            family="mcp",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="conflict",
                            target=target,
                            reason="scan-error",
                            detail=f"Failed to scan harness config {target}: {error}",
                        )
                    )
                    continue

                matching = [e for e in scan.entries if e.name == spec.name]
                entry = matching[0] if matching else None

                if entry is None or entry.state == "missing":
                    actions.append(
                        BootstrapAction(
                            family="mcp",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="link",
                            target=target,
                        )
                    )
                elif entry.state == "managed":
                    actions.append(
                        BootstrapAction(
                            family="mcp",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="already-linked",
                            detail=f"MCP server '{spec.name}' in {target.name} is already configured",
                        )
                    )
                elif entry.state in ("drifted", "unmanaged"):
                    actions.append(
                        BootstrapAction(
                            family="mcp",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="conflict",
                            target=target,
                            reason="target-occupied",
                            detail=f"Key '{spec.name}' in {target.name} is occupied ({entry.drift_detail or 'different configuration'})",
                        )
                    )
                elif entry.state == "unsupported":
                    actions.append(
                        BootstrapAction(
                            family="mcp",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="unsupported",
                            detail=entry.drift_detail or f"MCP server '{spec.name}' is unsupported on {adapter.label}",
                        )
                    )
                else:
                    actions.append(
                        BootstrapAction(
                            family="mcp",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="link",
                            target=target,
                        )
                    )

        return actions

    def _plan_hooks(self) -> list[BootstrapAction]:
        actions: list[BootstrapAction] = []
        if self.hooks_store is None or self.hooks_read_models is None:
            return []
        try:
            specs = self.hooks_store.list_managed()
        except Exception:
            return []

        enabled_harnesses_in_settings = set(self.hooks_read_models.enabled_harnesses())

        for spec in specs:
            ref = spec.id
            display_name = spec.description or spec.id

            for harness in spec.enabled_harnesses:
                adapter = self.hooks_read_models.find_adapter(harness)
                default_target = (
                    self.harness_kernel.context.home / f".{harness}" / "hooks.json"
                )
                target = adapter.config_path if adapter is not None else default_target

                # 1. Harness not installed on this device
                if adapter is None or not adapter.status().installed:
                    actions.append(
                        BootstrapAction(
                            family="hooks",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="harness-not-installed",
                            detail=f"Harness '{harness}' is not installed on this device",
                        )
                    )
                    continue

                # 2. Harness support disabled in settings
                if harness not in enabled_harnesses_in_settings:
                    actions.append(
                        BootstrapAction(
                            family="hooks",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="harness-support-disabled",
                            detail=f"Support for harness '{harness}' is disabled in settings",
                        )
                    )
                    continue

                # 3. Store no longer holds the asset
                if self.hooks_store.get_managed(spec.id) is None:
                    actions.append(
                        BootstrapAction(
                            family="hooks",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="asset-missing-from-store",
                            detail=f"Hook '{spec.id}' is missing from store",
                        )
                    )
                    continue

                # 4. Key-level inspection inside shared config file
                try:
                    scan = adapter.scan((spec,))
                except Exception as error:
                    actions.append(
                        BootstrapAction(
                            family="hooks",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="conflict",
                            target=target,
                            reason="scan-error",
                            detail=f"Failed to scan harness config {target}: {error}",
                        )
                    )
                    continue

                matching = [e for e in scan.entries if e.id == spec.id]
                entry = matching[0] if matching else None

                if entry is None or entry.state == "missing":
                    is_repr, reason, _ = adapter._mapper.representable(spec)
                    if not is_repr:
                        actions.append(
                            BootstrapAction(
                                family="hooks",
                                ref=ref,
                                display_name=display_name,
                                harness=harness,
                                action="skip",
                                target=target,
                                reason="unsupported",
                                detail=f"Hook '{spec.id}' is not supported on {adapter.label}: {reason}",
                            )
                        )
                    else:
                        actions.append(
                            BootstrapAction(
                                family="hooks",
                                ref=ref,
                                display_name=display_name,
                                harness=harness,
                                action="link",
                                target=target,
                            )
                        )
                elif entry.state == "managed":
                    actions.append(
                        BootstrapAction(
                            family="hooks",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="already-linked",
                            detail=f"Hook '{spec.id}' in {target.name} is already configured",
                        )
                    )
                elif entry.state in ("drifted", "unmanaged"):
                    actions.append(
                        BootstrapAction(
                            family="hooks",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="conflict",
                            target=target,
                            reason="target-occupied",
                            detail=f"Key '{spec.id}' in {target.name} is occupied ({entry.drift_detail or 'different configuration'})",
                        )
                    )
                elif entry.state == "unsupported":
                    actions.append(
                        BootstrapAction(
                            family="hooks",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="unsupported",
                            detail=entry.drift_detail or f"Hook '{spec.id}' is unsupported on {adapter.label}",
                        )
                    )
                else:
                    actions.append(
                        BootstrapAction(
                            family="hooks",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="link",
                            target=target,
                        )
                    )

        return actions

    def _plan_permissions(self) -> list[BootstrapAction]:
        actions: list[BootstrapAction] = []
        if self.permissions_store is None or self.permissions_read_models is None:
            return []
        try:
            specs = self.permissions_store.list_managed()
        except Exception:
            return []

        enabled_harnesses_in_settings = set(self.permissions_read_models.enabled_harnesses())

        for spec in specs:
            ref = spec.id
            display_name = spec.description or spec.id

            for harness in spec.enabled_harnesses:
                adapter = self.permissions_read_models.find_adapter(harness)
                default_target = (
                    self.harness_kernel.context.home / f".{harness}" / "permissions.json"
                )
                target = adapter.config_path if adapter is not None else default_target

                # 1. Harness not installed on this device
                if adapter is None or not adapter.status().installed:
                    actions.append(
                        BootstrapAction(
                            family="permissions",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="harness-not-installed",
                            detail=f"Harness '{harness}' is not installed on this device",
                        )
                    )
                    continue

                # 2. Harness support disabled in settings
                if harness not in enabled_harnesses_in_settings:
                    actions.append(
                        BootstrapAction(
                            family="permissions",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="harness-support-disabled",
                            detail=f"Support for harness '{harness}' is disabled in settings",
                        )
                    )
                    continue

                # 3. Store no longer holds the asset
                if self.permissions_store.get_managed(spec.id) is None:
                    actions.append(
                        BootstrapAction(
                            family="permissions",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="asset-missing-from-store",
                            detail=f"Permission '{spec.id}' is missing from store",
                        )
                    )
                    continue

                # 4. Key-level inspection inside shared config file
                try:
                    scan = adapter.scan((spec,))
                except Exception as error:
                    actions.append(
                        BootstrapAction(
                            family="permissions",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="conflict",
                            target=target,
                            reason="scan-error",
                            detail=f"Failed to scan harness config {target}: {error}",
                        )
                    )
                    continue

                matching = [e for e in scan.entries if e.id == spec.id]
                entry = matching[0] if matching else None

                if entry is None or entry.state == "missing":
                    is_repr, reason, _ = adapter._mapper.representable(spec)
                    if not is_repr:
                        actions.append(
                            BootstrapAction(
                                family="permissions",
                                ref=ref,
                                display_name=display_name,
                                harness=harness,
                                action="skip",
                                target=target,
                                reason="unsupported",
                                detail=f"Permission '{spec.id}' is not supported on {adapter.label}: {reason}",
                            )
                        )
                    else:
                        actions.append(
                            BootstrapAction(
                                family="permissions",
                                ref=ref,
                                display_name=display_name,
                                harness=harness,
                                action="link",
                                target=target,
                            )
                        )
                elif entry.state == "managed":
                    actions.append(
                        BootstrapAction(
                            family="permissions",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="already-linked",
                            detail=f"Permission '{spec.id}' in {target.name} is already configured",
                        )
                    )
                elif entry.state in ("drifted", "unmanaged"):
                    actions.append(
                        BootstrapAction(
                            family="permissions",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="conflict",
                            target=target,
                            reason="target-occupied",
                            detail=f"Key '{spec.id}' in {target.name} is occupied ({entry.drift_detail or 'different configuration'})",
                        )
                    )
                elif entry.state == "unsupported":
                    actions.append(
                        BootstrapAction(
                            family="permissions",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="skip",
                            target=target,
                            reason="unsupported",
                            detail=entry.drift_detail or f"Permission '{spec.id}' is unsupported on {adapter.label}",
                        )
                    )
                else:
                    actions.append(
                        BootstrapAction(
                            family="permissions",
                            ref=ref,
                            display_name=display_name,
                            harness=harness,
                            action="link",
                            target=target,
                        )
                    )

        return actions


__all__ = ["BootstrapPlanner"]
