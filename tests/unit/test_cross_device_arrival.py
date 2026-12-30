from __future__ import annotations

import json
import os
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from harness_asset_manager.application.container import build_backend_container
from harness_asset_manager.application.hooks.store import HookSpec
from harness_asset_manager.application.mcp.store import McpServerSpec, McpSource
from harness_asset_manager.application.permissions.store import PermissionSpec
from harness_asset_manager.application.slash_commands.models import SlashCommand
from harness_asset_manager.env_names import ALL_ENV_NAMES
from harness_asset_manager.paths import APP_NAME
from harness_asset_manager.portable_paths import from_portable_path
from tests.support.fake_home import (
    FakeHomeSpec,
    seed_skill_package,
    write_cli_stub,
)


class CrossDeviceArrivalTests(unittest.TestCase):
    def test_cross_device_store_migration_and_arrival(self) -> None:
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root_a = tmp_path / "machine-a"
            root_b = tmp_path / "machine-b"
            spec_a = FakeHomeSpec(
                root=root_a,
                home=root_a / "Users" / "alice",
                xdg_config_home=root_a / "Users" / "alice" / ".config",
                xdg_data_home=root_a / "Users" / "alice" / ".local" / "share",
                xdg_state_home=root_a / "Users" / "alice" / ".local" / "state",
            )
            spec_b = FakeHomeSpec(
                root=root_b,
                home=root_b / "home" / "bob",
                xdg_config_home=root_b / "home" / "bob" / ".config",
                xdg_data_home=root_b / "home" / "bob" / ".local" / "share",
                xdg_state_home=root_b / "home" / "bob" / ".local" / "state",
            )
            for spec in (spec_a, spec_b):
                for p in (
                    spec.skills_store_root,
                    spec.agents_root,
                    spec.codex_root,
                    spec.codex_legacy_root,
                    spec.claude_root,
                    spec.cursor_root,
                    spec.opencode_root,
                    spec.agy_root,
                    spec.hermes_skills_root,
                    spec.xdg_state_home,
                    spec.bin_dir,
                    spec.home / ".claude" / "agents",
                    spec.home / ".codex" / "agents",
                    spec.home / ".codex" / "prompts",
                ):
                    p.mkdir(parents=True, exist_ok=True)
                for executable in ("codex", "claude", "cursor-agent", "opencode", "agy", "hermes"):
                    write_cli_stub(spec.bin_dir / executable, executable)

            # === 1. Setup Machine A with assets across all domains ===
            container_a = build_backend_container(spec_a.env())

            # Skills
            skill_src = seed_skill_package(spec_a.home / "downloads", "shared-audit", "Shared Audit", body="Audit pkg")
            skill_dest = container_a.skills_store.ingest(
                source_path=skill_src,
                declared_name="Shared Audit",
                source_kind="github",
                source_locator="github:org/shared-audit",
                source_ref="main",
            )
            container_a.skills_mutations.enable_managed_package(skill_dest, "claude")
            container_a.skills_mutations.set_skill_tags("shared:shared-audit", ["starred", "devops", "core"])

            # Agents
            container_a.agents_store.create(name="Auditor", description="audits", prompt="audit prompt")
            container_a.agents_mutations.enable("auditor", "claude")
            container_a.agents_mutations.enable("auditor", "codex")

            # Slash Commands
            container_a.slash_command_store.create_command(
                SlashCommand(name="code-review", description="review code", prompt="$ARGUMENTS")
            )
            container_a.slash_command_mutations.sync_command("code-review", targets=["codex"])

            # MCP
            container_a.mcp_store.upsert_from_spec(
                McpServerSpec(
                    name="exa",
                    display_name="Exa",
                    source=McpSource.manual("exa"),
                    transport="stdio",
                    command="npx",
                    args=("-y", "exa-mcp-server"),
                )
            )
            container_a.mcp_mutations.enable_server("exa", "claude")

            # Hooks
            container_a.hooks_store.upsert_managed(
                HookSpec(
                    id="lint-hook",
                    event="pre_tool_use",
                    command="flake8",
                    match="file_write",
                )
            )
            container_a.hooks_mutations.enable_hook("lint-hook", "claude")

            # Permissions
            container_a.permissions_store.upsert_managed(
                PermissionSpec(
                    id="deny-secrets",
                    decision="deny",
                    scope="file_read",
                    pattern="/secrets/**",
                )
            )
            container_a.permissions_mutations.enable_permission("deny-secrets", "claude")

            # Verify Machine A state
            self.assertTrue((spec_a.claude_root / "shared-audit").is_symlink())
            self.assertTrue((spec_a.home / ".claude" / "agents" / "auditor.md").is_symlink())
            self.assertTrue((spec_a.home / ".codex" / "agents" / "auditor.toml").is_file())
            self.assertTrue((spec_a.home / ".codex" / "prompts" / "code-review.md").is_file())
            self.assertTrue(container_a.mcp_read_models.require_enabled_adapter("claude").has_binding("exa"))
            self.assertTrue(container_a.hooks_read_models.require_enabled_adapter("claude").has_binding("lint-hook"))
            self.assertTrue(container_a.permissions_read_models.require_enabled_adapter("claude").has_binding("deny-secrets"))

            # === 2. Copy store from Machine A to Machine B ===
            store_a = spec_a.xdg_data_home / APP_NAME
            store_b = spec_b.xdg_data_home / APP_NAME
            if store_b.exists():
                shutil.rmtree(store_b)
            shutil.copytree(store_a, store_b)

            # === 3. Start HAM backend on Machine B ===
            container_b = build_backend_container(spec_b.env())

            # Assert 1: Store assets are visible and manageable on Machine B
            agents_b = container_b.agents_inventory.build()
            self.assertEqual([e.ref for e in agents_b.entries], ["auditor"])

            skills_b = container_b.skills_queries.inventory()
            self.assertIn("shared-audit", [e.package_dir for e in skills_b.entries if e.package_dir])

            # Assert 1b: Asset tags survive arrival on Machine B
            skills_page_b = container_b.skills_queries.list_skills()
            audit_row = next(r for r in skills_page_b["rows"] if r["skillRef"] == "shared:shared-audit")
            self.assertEqual(audit_row["tags"], ["starred", "core", "devops"])
            detail_b = container_b.skills_queries.get_skill_detail("shared:shared-audit")
            self.assertIsNotNone(detail_b)
            self.assertEqual(detail_b["tags"], ["starred", "core", "devops"])

            commands_b = container_b.slash_command_queries.list_commands()
            self.assertEqual([c["name"] for c in commands_b["commands"]], ["code-review"])

            mcp_b = container_b.mcp_store.list_managed()
            self.assertEqual([s.name for s in mcp_b], ["exa"])

            hooks_b = container_b.hooks_store.list_managed()
            self.assertEqual([h.id for h in hooks_b], ["lint-hook"])

            perms_b = container_b.permissions_store.list_managed()
            self.assertEqual([p.id for p in perms_b], ["deny-secrets"])

            # Assert 2: Bindings on Machine B show up as disabled (links don't exist on B yet), not broken/error
            auditor_entry = next(e for e in agents_b.entries if e.ref == "auditor")
            for binding in auditor_entry.bindings:
                self.assertEqual(
                    binding.state,
                    "disabled",
                    f"Agent binding for {binding.harness} should be disabled on fresh machine, got {binding.state}",
                )

            # Assert 3: Bootstrap plan on Machine B identifies all 7 bindings from Machine A
            plan_b = container_b.bootstrap_planner.plan()
            self.assertEqual(
                len(plan_b.linkable),
                7,
                f"Expected 7 linkable actions on arrival, got {len(plan_b.linkable)}: {plan_b.linkable}",
            )
            self.assertEqual(
                {(a.family, a.ref, a.harness) for a in plan_b.linkable},
                {
                    ("skills", "shared:shared-audit", "claude"),
                    ("agents", "auditor", "claude"),
                    ("agents", "auditor", "codex"),
                    ("slash_commands", "code-review", "codex"),
                    ("mcp", "exa", "claude"),
                    ("hooks", "lint-hook", "claude"),
                    ("permissions", "deny-secrets", "claude"),
                },
            )

            # Assert 4: Apply bootstrap on Machine B creates all valid bindings rooted under Bob's home
            results_b = container_b.bootstrap_applier.apply(plan_b.linkable)
            self.assertEqual(len(results_b), 7)
            self.assertTrue(all(r.status == "applied" for r in results_b))

            b_claude_link = spec_b.home / ".claude" / "agents" / "auditor.md"
            self.assertTrue(b_claude_link.is_symlink())
            self.assertEqual(
                b_claude_link.resolve(),
                (spec_b.agents_root / "auditor.md").resolve(),
            )

            b_codex_file = spec_b.home / ".codex" / "agents" / "auditor.toml"
            self.assertTrue(b_codex_file.is_file())

            b_skill_link = spec_b.claude_root / "shared-audit"
            self.assertTrue(b_skill_link.is_symlink())
            self.assertEqual(
                b_skill_link.resolve(),
                (spec_b.skills_store_root / "shared-audit").resolve(),
            )

            b_cmd_file = spec_b.home / ".codex" / "prompts" / "code-review.md"
            self.assertTrue(b_cmd_file.is_file())

            # Verify MCP, Hooks, Permissions live on Bob's machine
            self.assertTrue(container_b.mcp_read_models.require_enabled_adapter("claude").has_binding("exa"))
            self.assertTrue(container_b.hooks_read_models.require_enabled_adapter("claude").has_binding("lint-hook"))
            self.assertTrue(container_b.permissions_read_models.require_enabled_adapter("claude").has_binding("deny-secrets"))

            # Assert 5: Idempotence — re-running planner on Machine B yields 0 linkable actions
            plan_b_second = container_b.bootstrap_planner.plan()
            self.assertEqual(len(plan_b_second.linkable), 0)
            self.assertEqual(len(plan_b_second.skipped), 7)
            self.assertTrue(all(a.reason == "already-linked" for a in plan_b_second.skipped))

            # Re-applying yields status=applied as a no-op
            reapply_results = container_b.bootstrap_applier.apply(plan_b.actions)
            self.assertTrue(all(r.status == "applied" for r in reapply_results))

            # Assert 6: Reconcile / auto-adopt runs cleanly without crashing or corrupting store
            container_b.agents_reconcile.reconcile()
            container_b.skills_queries.inventory()
            container_b.slash_command_queries.list_commands()
            container_b.mcp_read_models.snapshot()
            container_b.hooks_read_models.snapshot()
            container_b.permissions_read_models.snapshot()

            # Assert 7: No paths from Machine A leak into Machine B's persisted state files
            ledger_text = container_b.paths.bindings_ledger_path.read_text(encoding="utf-8")
            self.assertNotIn(str(root_a), ledger_text)
            self.assertIn("~/", ledger_text)

            sync_state_text = container_b.paths.slash_command_sync_state_path.read_text(encoding="utf-8")
            self.assertNotIn(str(root_a), sync_state_text)

    def test_cross_device_legacy_absolute_paths_degrade_safely(self) -> None:
        """When a legacy store with machine A's absolute paths is copied to machine B,
        machine B safely treats those records as unusable/no-record without crashing.
        """
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root_b = tmp_path / "machine-b"
            spec_b = FakeHomeSpec(
                root=root_b,
                home=root_b / "home" / "bob",
                xdg_config_home=root_b / "home" / "bob" / ".config",
                xdg_data_home=root_b / "home" / "bob" / ".local" / "share",
                xdg_state_home=root_b / "home" / "bob" / ".local" / "state",
            )
            for p in (
                spec_b.skills_store_root,
                spec_b.agents_root,
                spec_b.codex_root,
                spec_b.claude_root,
                spec_b.xdg_state_home,
                spec_b.bin_dir,
                spec_b.home / ".claude" / "agents",
            ):
                p.mkdir(parents=True, exist_ok=True)
            for executable in ("codex", "claude", "cursor-agent", "opencode", "agy", "hermes"):
                write_cli_stub(spec_b.bin_dir / executable, executable)

            store_b = spec_b.xdg_data_home / APP_NAME
            store_b.mkdir(parents=True, exist_ok=True)

            # Create agent in store
            (spec_b.agents_root / "reviewer.md").write_text(
                "---\nname: Reviewer\ndescription: reviews\n---\nPrompt", encoding="utf-8"
            )

            # Write legacy bindings.json with foreign machine A absolute paths
            foreign_ledger = {
                "version": 1,
                "agents": {
                    "reviewer": {
                        "claude": {
                            "target": "/Users/alice/.local/share/harnessam/agents/reviewer.md",
                            "linkedAt": 12345.0,
                            "storeSha256": "sha256:abc",
                        }
                    }
                },
            }
            (store_b / "bindings.json").write_text(json.dumps(foreign_ledger, indent=2), encoding="utf-8")

            # Write legacy slash commands sync-state with foreign machine A absolute paths
            slash_dir = store_b / "slash-commands"
            slash_dir.mkdir(parents=True, exist_ok=True)
            foreign_sync = {
                "version": 2,
                "commands": {
                    "test-cmd": {
                        "claude": {
                            "target": "claude",
                            "path": "/Users/alice/.claude/commands/test-cmd.md",
                            "contentHash": "sha256:def",
                            "renderFormat": "frontmatter_markdown",
                        }
                    }
                },
            }
            (slash_dir / "sync-state.json").write_text(json.dumps(foreign_sync, indent=2), encoding="utf-8")

            # Start container on machine B
            container_b = build_backend_container(spec_b.env())

            # Verify that machine B loaded without crashing and treated foreign records as disabled / no-record
            agents_b = container_b.agents_inventory.build()
            self.assertEqual([e.ref for e in agents_b.entries], ["reviewer"])
            reviewer_entry = agents_b.entries[0]
            for binding in reviewer_entry.bindings:
                self.assertEqual(binding.state, "disabled")

            # Re-enabling creates local binding with portable path
            container_b.agents_mutations.enable("reviewer", "claude")
            self.assertTrue((spec_b.home / ".claude" / "agents" / "reviewer.md").is_symlink())

            updated_ledger = json.loads(container_b.paths.bindings_ledger_path.read_text(encoding="utf-8"))
            self.assertEqual(
                updated_ledger["agents"]["reviewer"]["claude"]["target"],
                "~/.local/share/harnessam/agents/reviewer.md",
            )

    def test_cross_device_bootstrap_pressure_invariants(self) -> None:
        """Pressure-test bootstrap invariants:
        - Additive-only: local bindings on machine B survive bootstrap of A's assets untouched
        - Occupied target refusal: foreign occupied files are not clobbered without explicit permission
        - Harness absent: intent for uninstalled harnesses degrades to skip, never error
        - Corrupt ledgers: unparseable files degrade to empty plan, never 500 or crash
        """
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root_a = tmp_path / "machine-a"
            root_b = tmp_path / "machine-b"
            spec_a = FakeHomeSpec(
                root=root_a,
                home=root_a / "Users" / "alice",
                xdg_config_home=root_a / "Users" / "alice" / ".config",
                xdg_data_home=root_a / "Users" / "alice" / ".local" / "share",
                xdg_state_home=root_a / "Users" / "alice" / ".local" / "state",
            )
            spec_b = FakeHomeSpec(
                root=root_b,
                home=root_b / "home" / "bob",
                xdg_config_home=root_b / "home" / "bob" / ".config",
                xdg_data_home=root_b / "home" / "bob" / ".local" / "share",
                xdg_state_home=root_b / "home" / "bob" / ".local" / "state",
            )
            for spec in (spec_a, spec_b):
                for p in (
                    spec.skills_store_root,
                    spec.agents_root,
                    spec.claude_root,
                    spec.codex_root,
                    spec.xdg_state_home,
                    spec.bin_dir,
                    spec.home / ".claude" / "agents",
                    spec.home / ".codex" / "agents",
                    spec.home / ".codex" / "prompts",
                ):
                    p.mkdir(parents=True, exist_ok=True)
            # Machine A has claude and codex
            for executable in ("codex", "claude"):
                write_cli_stub(spec_a.bin_dir / executable, executable)
            # Machine B has ONLY claude (codex is NOT installed on B)
            write_cli_stub(spec_b.bin_dir / "claude", "claude")
            if (spec_b.home / ".codex").exists():
                shutil.rmtree(spec_b.home / ".codex")
            if spec_b.codex_root.exists():
                shutil.rmtree(spec_b.codex_root)

            # Machine A creates auditor and syncs to claude AND codex
            container_a = build_backend_container(spec_a.env())
            container_a.agents_store.create(name="Auditor", description="audits", prompt="audit prompt")
            container_a.agents_mutations.enable("auditor", "claude")
            container_a.agents_mutations.enable("auditor", "codex")

            # Copy store from A to B
            store_a = spec_a.xdg_data_home / APP_NAME
            store_b = spec_b.xdg_data_home / APP_NAME
            if store_b.exists():
                shutil.rmtree(store_b)
            shutil.copytree(store_a, store_b)

            container_b = build_backend_container(spec_b.env())

            # 1. Additive-only: B creates a local agent BEFORE bootstrapping A's assets
            container_b.agents_store.create(name="LocalAgent", description="local", prompt="local prompt")
            container_b.agents_mutations.enable("localagent", "claude")
            local_agent_link = spec_b.home / ".claude" / "agents" / "localagent.md"
            self.assertTrue(local_agent_link.is_symlink())

            # 2. Occupied target refusal: put a foreign file where auditor would be linked on B
            auditor_claude_target = spec_b.home / ".claude" / "agents" / "auditor.md"
            auditor_claude_target.write_text("pre-existing foreign file", encoding="utf-8")

            # 3. Plan on B
            plan = container_b.bootstrap_planner.plan()

            # Verify:
            # - auditor on codex -> skip (harness-not-installed on B)
            # - auditor on claude -> conflict (target-occupied on B)
            codex_action = next(a for a in plan.actions if a.ref == "auditor" and a.harness == "codex")
            self.assertEqual(codex_action.action, "skip")
            self.assertEqual(codex_action.reason, "harness-not-installed")

            claude_action = next(a for a in plan.actions if a.ref == "auditor" and a.harness == "claude")
            self.assertEqual(claude_action.action, "conflict")
            self.assertEqual(claude_action.reason, "target-occupied")

            # Apply only linkable (none) -> foreign file unchanged
            container_b.bootstrap_applier.apply(plan.linkable)
            self.assertEqual(auditor_claude_target.read_text(encoding="utf-8"), "pre-existing foreign file")

            # Try applying conflict action without allow_conflicts -> refuses
            refused = container_b.bootstrap_applier.apply([claude_action], allow_conflicts=False)
            self.assertEqual(refused[0].status, "failed")
            self.assertIn("overwrite", refused[0].error or "")
            self.assertEqual(auditor_claude_target.read_text(encoding="utf-8"), "pre-existing foreign file")

            # Verify local agent was untouched throughout all of this
            self.assertTrue(local_agent_link.is_symlink())

            # 4. Corrupt ledger degradation
            container_b.paths.bindings_ledger_path.write_text("{corrupt-json", encoding="utf-8")
            degraded_plan = container_b.bootstrap_planner.plan()
            # Degrades safely without raising; returns whatever else is valid or empty
            self.assertTrue(isinstance(degraded_plan.actions, tuple))

    def _clean_machine_env(self, home: Path, bin_dir: Path):
        cleaned = dict(os.environ)
        for key in (
            "XDG_CONFIG_HOME",
            "XDG_DATA_HOME",
            "XDG_STATE_HOME",
            *ALL_ENV_NAMES,
        ):
            cleaned.pop(key, None)
        cleaned["HOME"] = str(home)
        cleaned["PATH"] = f"{bin_dir}:{os.environ.get('PATH', '')}"
        return mock.patch.dict("os.environ", cleaned, clear=True)

    def _init_clean_machine_dirs(self, machine_root: Path) -> tuple[Path, Path]:
        home = machine_root / "home"
        bin_dir = machine_root / "bin"
        for p in (
            home / ".claude" / "skills",
            home / ".claude" / "agents",
            home / ".codex" / "skills",
            home / ".codex" / "agents",
            home / ".codex" / "prompts",
            bin_dir,
        ):
            p.mkdir(parents=True, exist_ok=True)
        for executable in ("claude", "codex"):
            write_cli_stub(bin_dir / executable, executable)
        (home / ".claude" / "settings.json").write_text(
            json.dumps({"theme": "light", "model": "sonnet"}, indent=2) + "\n",
            encoding="utf-8",
        )
        return home, bin_dir

    def _populate_all_families(self, home: Path, container) -> None:
        (home / ".claude" / "settings.json").write_text(
            json.dumps({"theme": "dark", "model": "opus"}, indent=2) + "\n",
            encoding="utf-8",
        )

        # Skills + tags + archive
        skill_src = seed_skill_package(home / "downloads", "shared-audit", "Shared Audit", body="Audit pkg")
        skill_dest = container.skills_store.ingest(
            source_path=skill_src,
            declared_name="Shared Audit",
            source_kind="github",
            source_locator="github:org/shared-audit",
            source_ref="main",
        )
        container.skills_mutations.enable_managed_package(skill_dest, "claude")
        container.skills_mutations.set_skill_tags("shared:shared-audit", ["starred", "core"])
        container.skills_queries.archive.set_archived("skills", "old:archived-skill", archived=True)

        # Agents + codex sidecar
        container.agents_store.create(name="Auditor", description="audits", prompt="audit prompt")
        container.agents_store.write_codex_extras("auditor", {"model": "gpt-5"})
        container.agents_mutations.enable("auditor", "claude")
        container.agents_mutations.enable("auditor", "codex")

        # Slash commands
        container.slash_command_store.create_command(
            SlashCommand(name="code-review", description="review code", prompt="$ARGUMENTS")
        )
        container.slash_command_mutations.sync_command("code-review", targets=["codex"])

        # MCP
        container.mcp_store.upsert_from_spec(
            McpServerSpec(
                name="exa",
                display_name="Exa",
                source=McpSource.manual("exa"),
                transport="stdio",
                command="npx",
                args=("-y", "exa-mcp-server"),
            )
        )
        container.mcp_mutations.enable_server("exa", "claude")

        # Hooks
        container.hooks_store.upsert_managed(
            HookSpec(id="lint-hook", event="pre_tool_use", command="flake8", match="file_write")
        )
        container.hooks_mutations.enable_hook("lint-hook", "claude")

        # Permissions
        container.permissions_store.upsert_managed(
            PermissionSpec(id="deny-secrets", decision="deny", scope="file_read", pattern="/secrets/**")
        )
        container.permissions_mutations.enable_permission("deny-secrets", "claude")

        # Configs
        container.configs_mutations.enable("claude")

    def test_move_store_and_cross_device_sync_portability(self) -> None:
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            home_a, bin_a = self._init_clean_machine_dirs(tmp_path / "machine-a")

            # === Machine A: populate ~/.harnessam then move to ~/hq/harness ===
            with self._clean_machine_env(home_a, bin_a):
                container_a = build_backend_container()
                self._populate_all_families(home_a, container_a)
                default_a = home_a / f".{APP_NAME}"
                self.assertEqual(container_a.paths.data_dir, default_a)
                (container_a.paths.api_token_path).write_text("device-a-token\n", encoding="utf-8")

                move_res = container_a.store_location.move_store("~/hq/harness")
                hq_a = home_a / "hq" / "harness"
                self.assertEqual(move_res.store_dir, hq_a)
                self.assertFalse(move_res.failed_links)
                container_a = container_a.rebuild()

                # Symlinks on Machine A repointed to ~/hq/harness
                skill_link_a = home_a / ".claude" / "skills" / "shared-audit"
                agent_link_a = home_a / ".claude" / "agents" / "auditor.md"
                self.assertEqual(skill_link_a.resolve(), (hq_a / "skills" / "shared-audit").resolve())
                self.assertEqual(agent_link_a.resolve(), (hq_a / "agents" / "auditor.md").resolve())

                # Device-local artifacts stay on the device and out of ~/hq/harness
                self.assertEqual(container_a.paths.api_token_path.read_text(encoding="utf-8"), "device-a-token\n")
                self.assertTrue(container_a.paths.mutation_audit_path.is_file())
                self.assertFalse((hq_a / "api-token").exists())
                self.assertFalse((hq_a / "audit.log").exists())
                self.assertFalse((hq_a / "store.json").exists())

                # Zero machine-A home paths inside synced store files
                for file_path in hq_a.rglob("*"):
                    if file_path.is_file():
                        content = file_path.read_text(encoding="utf-8", errors="ignore")
                        self.assertNotIn(
                            str(home_a),
                            content,
                            f"Found machine-A home path leaked in {file_path}",
                        )

            # === Machine B scenarios (a) same path, (b) different path, (c) outside HOME ===
            scenarios = [
                ("machine-b-same", "~/hq/harness", lambda h: h / "hq" / "harness"),
                ("machine-b-diff", "~/sync/harness", lambda h: h / "sync" / "harness"),
                ("machine-b-ext", None, lambda _h: tmp_path / "ext-b" / "external-store"),
            ]
            for label, spec_arg, dest_fn in scenarios:
                home_b, bin_b = self._init_clean_machine_dirs(tmp_path / label)
                dest_b = dest_fn(home_b)
                dest_b.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(hq_a, dest_b)
                arg = spec_arg if spec_arg is not None else str(dest_b)

                with self._clean_machine_env(home_b, bin_b):
                    container_b = build_backend_container()
                    use_res = container_b.store_location.use_store(arg)
                    self.assertEqual(use_res.store_dir, dest_b)
                    container_b = container_b.rebuild()
                    self.assertEqual(container_b.paths.data_dir, dest_b)

                    plan_b = container_b.bootstrap_planner.plan()
                    self.assertEqual(
                        {(a.family, a.ref, a.harness) for a in plan_b.linkable},
                        {
                            ("skills", "shared:shared-audit", "claude"),
                            ("agents", "auditor", "claude"),
                            ("agents", "auditor", "codex"),
                            ("slash_commands", "code-review", "codex"),
                            ("mcp", "exa", "claude"),
                            ("hooks", "lint-hook", "claude"),
                            ("permissions", "deny-secrets", "claude"),
                        },
                    )
                    results_b = container_b.bootstrap_applier.apply(plan_b.linkable)
                    self.assertTrue(all(r.status == "applied" for r in results_b))

                    # Verify bindings resolve against Machine B's dest_b
                    self.assertEqual(
                        (home_b / ".claude" / "skills" / "shared-audit").resolve(),
                        (dest_b / "skills" / "shared-audit").resolve(),
                    )
                    self.assertEqual(
                        (home_b / ".claude" / "agents" / "auditor.md").resolve(),
                        (dest_b / "agents" / "auditor.md").resolve(),
                    )
                    self.assertTrue((home_b / ".codex" / "agents" / "auditor.toml").is_file())
                    self.assertTrue((home_b / ".codex" / "prompts" / "code-review.md").is_file())

                    # Verify tags, archive, and config restore/list on Machine B
                    audit_row = next(
                        r for r in container_b.skills_queries.list_skills()["rows"]
                        if r["skillRef"] == "shared:shared-audit"
                    )
                    self.assertEqual(audit_row["tags"], ["starred", "core"])
                    self.assertTrue(container_b.skills_queries.archive.is_archived("skills", "old:archived-skill"))

                    container_b.configs_mutations.restore("claude")
                    cfg_entry = container_b.configs_queries.list_configs()["claude"]
                    self.assertTrue(cfg_entry["managed"])
                    self.assertEqual(cfg_entry["driftState"], "—")
                    self.assertEqual(cfg_entry["sourceFile"], str(home_b / ".claude" / "settings.json"))
                    self.assertEqual(cfg_entry["preferences"], {"theme": "dark", "model": "opus"})

                    if label == "machine-b-ext":
                        # Outside-HOME store uses $STORE/... in bindings.json when new bindings are saved
                        container_b.agents_store.create(name="ExtAgent", description="ext", prompt="ext")
                        container_b.agents_mutations.enable("extagent", "claude")
                        raw_ledger = container_b.paths.bindings_ledger_path.read_text(encoding="utf-8")
                        self.assertIn("$STORE/agents/extagent.md", raw_ledger)

                        # Foreign sibling directory next to external store is NOT treated as local
                        sibling_foreign = dest_b.parent / "other-machine" / "agents" / "rival.md"
                        self.assertIsNone(
                            from_portable_path(
                                str(sibling_foreign),
                                home=home_b,
                                extra_local_roots=(
                                    container_b.paths.data_dir,
                                    container_b.paths.default_data_dir.parent,
                                    container_b.paths.config_dir.parent,
                                    container_b.paths.state_dir.parent,
                                ),
                                store_root=container_b.paths.data_dir,
                            )
                        )
                        container_b.agents_store.create(name="Rival", description="rival", prompt="rival")
                        ledger_data = json.loads(raw_ledger)
                        ledger_data["agents"]["rival"] = {
                            "claude": {
                                "target": str(sibling_foreign),
                                "linkedAt": 1.0,
                                "storeSha256": None,
                                "renderedSha256": None,
                                "renderedSize": None,
                                "renderedMtimeNs": None,
                            }
                        }
                        container_b.paths.bindings_ledger_path.write_text(
                            json.dumps(ledger_data, indent=2) + "\n",
                            encoding="utf-8",
                        )
                        rival_action = next(
                            a for a in container_b.bootstrap_planner.plan().actions
                            if a.family == "agents" and a.ref == "rival" and a.harness == "claude"
                        )
                        self.assertEqual(rival_action.action, "skip")
                        self.assertEqual(rival_action.reason, "asset-missing-from-store")

            # === (d) Machine A outside-HOME store ($STORE/...) synced to Machine B ~/hq/harness ===
            home_a2, bin_a2 = self._init_clean_machine_dirs(tmp_path / "machine-a2")
            ext_a2 = tmp_path / "ext-a2" / "shared-store"
            with self._clean_machine_env(home_a2, bin_a2):
                container_a2 = build_backend_container()
                self._populate_all_families(home_a2, container_a2)
                container_a2.store_location.move_store(str(ext_a2))
                a2_ledger = (ext_a2 / "bindings.json").read_text(encoding="utf-8")
                self.assertIn("$STORE/agents/auditor.md", a2_ledger)

            home_b4, bin_b4 = self._init_clean_machine_dirs(tmp_path / "machine-b4")
            hq_b4 = home_b4 / "hq" / "harness"
            hq_b4.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(ext_a2, hq_b4)
            with self._clean_machine_env(home_b4, bin_b4):
                container_b4 = build_backend_container()
                container_b4.store_location.use_store("~/hq/harness")
                container_b4 = container_b4.rebuild()
                plan_b4 = container_b4.bootstrap_planner.plan()
                self.assertEqual(len(plan_b4.linkable), 7)
                apply_b4 = container_b4.bootstrap_applier.apply(plan_b4.linkable)
                self.assertTrue(all(r.status == "applied" for r in apply_b4))
                self.assertEqual(
                    (home_b4 / ".claude" / "agents" / "auditor.md").resolve(),
                    (hq_b4 / "agents" / "auditor.md").resolve(),
                )


if __name__ == "__main__":
    unittest.main()

