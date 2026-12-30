from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from harness_asset_manager.application.bootstrap import BootstrapDismissalStore
from harness_asset_manager.application.container import (
    StoreUnavailableError,
    build_backend_container,
)
from harness_asset_manager.application.hooks.store import HookSpec
from harness_asset_manager.application.mcp.store import McpServerSpec, McpSource
from harness_asset_manager.application.permissions.store import PermissionSpec
from harness_asset_manager.application.slash_commands.models import SlashCommand
from harness_asset_manager.env_names import (
    ALL_ENV_NAMES,
    STATE_DIR_ENV,
    STORE_DIR_ENV,
)
from harness_asset_manager.errors import MutationError
from tests.support.fake_home import seed_skill_package, write_cli_stub


def _patch_clean_env(home: Path, bin_dir: Path, extra: dict[str, str] | None = None):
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
    if extra:
        cleaned.update(extra)
    return mock.patch.dict("os.environ", cleaned, clear=True)


class StoreLocationServiceTests(unittest.TestCase):
    def _setup_populated_default_store(self, root: Path):
        home = root / "home"
        bin_dir = root / "bin"
        for p in (
            home / ".claude" / "skills",
            home / ".claude" / "agents",
            home / ".hermes" / "skills",
            home / ".hermes" / "profiles" / "my-bot" / "skills" / "harnessam",
            home / ".gemini" / "antigravity-cli" / "skills",
            bin_dir,
        ):
            p.mkdir(parents=True, exist_ok=True)
        for exe in ("claude", "hermes", "agy"):
            write_cli_stub(bin_dir / exe, exe)

        container = build_backend_container()

        # Skills
        skill_src = seed_skill_package(home / "downloads", "shared-audit", "Shared Audit", body="Audit")
        skill_dest = container.skills_store.ingest(
            source_path=skill_src,
            declared_name="Shared Audit",
            source_kind="github",
            source_locator="github:org/shared-audit",
            source_ref="main",
        )
        container.skills_mutations.enable_managed_package(skill_dest, "claude")
        container.skills_mutations.enable_managed_package(skill_dest, "hermes")
        container.skills_mutations.enable_managed_package(skill_dest, "hermes:my-bot")
        container.skills_mutations.set_skill_tags("shared:shared-audit", ["starred", "core"])

        # Legacy Hermes category + alias links
        legacy_hermes_cat = home / ".hermes" / "skills" / "harness-asset-manager"
        legacy_hermes_cat.mkdir(parents=True, exist_ok=True)
        (legacy_hermes_cat / "shared-audit").symlink_to(skill_dest.resolve())
        (home / ".gemini" / "antigravity-cli" / "skills" / "agtx-shared-audit").symlink_to(
            skill_dest.resolve()
        )
        unrelated_target = root / "external-skill"
        unrelated_target.mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "skills" / "unrelated").symlink_to(unrelated_target)

        # Agents + hidden sidecars
        container.agents_store.create(name="Auditor", description="audits", prompt="audit prompt")
        container.agents_store.write_codex_extras("auditor", {"model": "gpt-5"})
        container.agents_store.write_hermes_extras("auditor", {"provider": "openrouter"})
        container.agents_mutations.enable("auditor", "claude")

        # Slash commands, MCP, Hooks, Permissions, Configs
        container.slash_command_store.create_command(
            SlashCommand(name="code-review", description="review", prompt="$ARGUMENTS")
        )
        container.slash_command_mutations.sync_command("code-review", targets=["claude"])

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

        container.hooks_store.upsert_managed(
            HookSpec(id="lint-hook", event="pre_tool_use", command="flake8", match="file_write")
        )
        container.hooks_mutations.enable_hook("lint-hook", "claude")

        container.permissions_store.upsert_managed(
            PermissionSpec(id="deny-secrets", decision="deny", scope="file_read", pattern="/secrets/**")
        )
        container.permissions_mutations.enable_permission("deny-secrets", "claude")

        # Configs manifest with absolute sourceFile to verify normalization
        configs_dir = container.paths.configs_dir
        configs_dir.mkdir(parents=True, exist_ok=True)
        (configs_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "configs": {
                        "claude": {
                            "sourceFile": str(home / ".claude" / "settings.json"),
                            "preferences": {"theme": "dark"},
                            "capturedAt": "2026-01-01T00:00:00Z",
                            "revision": "rev1",
                        }
                    },
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

        # Archive + Settings
        container.skills_queries.archive.set_archived("skills", "old:skill", archived=True)
        container.settings_mutations.set_harness_support("agy", False)

        # Machine state lives outside the store
        default_dir = container.paths.data_dir
        (container.paths.state_dir / "api-token").write_text("secret-token\n", encoding="utf-8")
        BootstrapDismissalStore(container.paths.state_dir).dismiss()
        (default_dir / ".git").mkdir(parents=True, exist_ok=True)
        (default_dir / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (default_dir / "custom-notes").mkdir(parents=True, exist_ok=True)
        (default_dir / "custom-notes" / "readme.txt").write_text("keep me\n", encoding="utf-8")
        (skill_dest / ".DS_Store").write_text("junk", encoding="utf-8")
        (skill_dest / "SKILL.sync-conflict-20260101.md").write_text("conflict", encoding="utf-8")

        return home, bin_dir, container

    def test_move_store_copies_portable_items_repoints_symlinks_and_preserves_local_state(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            bin_dir = root / "bin"
            with _patch_clean_env(home, bin_dir):
                home, bin_dir, container = self._setup_populated_default_store(root)
                default_dir = container.paths.data_dir
                dest = home / "hq" / "harness"

                result = container.store_location.move_store("~/hq/harness")

                self.assertEqual(result.mode, "move")
                self.assertEqual(result.previous_store_dir, default_dir)
                self.assertEqual(result.store_dir, dest)
                self.assertTrue(result.is_custom)
                self.assertEqual(result.failed_links, ())
                self.assertEqual(result.repointed_links, 6)

                # Portable items exist in destination
                self.assertTrue((dest / "skills" / "shared-audit" / "SKILL.md").is_file())
                self.assertTrue((dest / "skills-manifest.json").is_file())
                self.assertTrue((dest / "agents" / "auditor.md").is_file())
                self.assertTrue((dest / "agents" / ".auditor.codex.toml").is_file())
                self.assertTrue((dest / "agents" / ".auditor.hermes.toml").is_file())
                self.assertTrue((dest / "bindings.json").is_file())
                self.assertTrue((dest / "slash-commands" / "commands" / "code-review.toml").is_file())
                self.assertTrue((dest / "slash-commands" / "sync-state.json").is_file())
                self.assertTrue((dest / "mcp" / "manifest.json").is_file())
                self.assertTrue((dest / "hooks" / "manifest.json").is_file())
                self.assertTrue((dest / "permissions" / "manifest.json").is_file())
                self.assertTrue((dest / "configs" / "manifest.json").is_file())
                self.assertTrue((dest / "asset-tags.json").is_file())
                self.assertTrue((dest / "asset-archive.json").is_file())
                self.assertTrue((dest / "settings.json").is_file())
                self.assertTrue((dest / ".gitignore").is_file())

                # Nothing is filtered out: a move takes every file in the store
                for rel in (
                    "skills/shared-audit/.DS_Store",
                    "skills/shared-audit/SKILL.sync-conflict-20260101.md",
                    ".git/HEAD",
                    "custom-notes/readme.txt",
                ):
                    self.assertTrue((dest / rel).is_file(), rel)

                # Rewritten bindings.json and normalized configs/manifest.json
                bindings_data = json.loads((dest / "bindings.json").read_text(encoding="utf-8"))
                self.assertEqual(
                    bindings_data["agents"]["auditor"]["claude"]["target"],
                    "~/hq/harness/agents/auditor.md",
                )
                configs_data = json.loads((dest / "configs" / "manifest.json").read_text(encoding="utf-8"))
                self.assertEqual(
                    configs_data["configs"]["claude"]["sourceFile"],
                    "~/.claude/settings.json",
                )

                # Nothing of the user's stays behind, and machine state was never in the store
                self.assertFalse(default_dir.exists())
                self.assertFalse((dest / "api-token").exists())
                self.assertTrue(container.paths.store_config_path.is_file())

                # Live harness symlinks repointed to dest
                for link in (
                    home / ".claude" / "skills" / "shared-audit",
                    home / ".hermes" / "skills" / "harnessam" / "shared-audit",
                    home / ".hermes" / "skills" / "harness-asset-manager" / "shared-audit",
                    home / ".hermes" / "profiles" / "my-bot" / "skills" / "harnessam" / "shared-audit",
                    home / ".gemini" / "antigravity-cli" / "skills" / "agtx-shared-audit",
                ):
                    self.assertTrue(link.is_symlink())
                    self.assertEqual(link.resolve(), (dest / "skills" / "shared-audit").resolve())

                agent_link = home / ".claude" / "agents" / "auditor.md"
                self.assertTrue(agent_link.is_symlink())
                self.assertEqual(agent_link.resolve(), (dest / "agents" / "auditor.md").resolve())

                # Unrelated symlink untouched
                self.assertEqual(
                    (home / ".claude" / "skills" / "unrelated").resolve(),
                    (root / "external-skill").resolve(),
                )

                # Store pointer file recorded
                pointer = json.loads(container.paths.store_config_path.read_text(encoding="utf-8"))
                self.assertEqual(pointer, {"version": 1, "storeDir": "~/hq/harness"})

                # Rebuild container and move outside HOME -> uses $STORE in bindings.json and cleans old custom dir
                reloaded = container.rebuild()
                self.assertEqual(reloaded.paths.data_dir, dest)
                ext_dest = root / "external-store"
                res2 = reloaded.store_location.move_store(ext_dest)
                self.assertEqual(res2.repointed_links, 6)
                self.assertFalse(dest.exists())
                ext_bindings = json.loads((ext_dest / "bindings.json").read_text(encoding="utf-8"))
                self.assertEqual(
                    ext_bindings["agents"]["auditor"]["claude"]["target"],
                    "$STORE/agents/auditor.md",
                )

                # Move back to the default, which the first move removed
                reloaded2 = reloaded.rebuild()
                res3 = reloaded2.store_location.move_store(default_dir)
                self.assertFalse(res3.is_custom)
                self.assertEqual(res3.repointed_links, 6)
                self.assertFalse(container.paths.store_config_path.exists())
                self.assertFalse(ext_dest.exists())
                self.assertTrue((default_dir / "skills" / "shared-audit" / "SKILL.md").is_file())
                self.assertEqual(
                    (home / ".claude" / "agents" / "auditor.md").resolve(),
                    (default_dir / "agents" / "auditor.md").resolve(),
                )

    def test_move_keeps_files_that_look_like_sync_junk(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            with _patch_clean_env(home, root / "bin"):
                container = build_backend_container()
                store = container.paths.data_dir
                names = (
                    "skills/merge-conflicts/SKILL.md",
                    "skills/demo/scripts/resolve-conflict.py",
                    "skills/demo/scripts/uv.lock",
                    "skills/demo/notes.bak",
                    "skills/syncthing-setup/SKILL.md",
                    "agents/conflict-resolver.md",
                    "README.md",
                )
                for name in names:
                    (store / name).parent.mkdir(parents=True, exist_ok=True)
                    (store / name).write_text(name, encoding="utf-8")

                container.store_location.move_store("~/hq")

                for name in names:
                    self.assertEqual((home / "hq" / name).read_text(encoding="utf-8"), name)
                self.assertFalse(store.exists())

    def test_missing_custom_store_is_reported_not_recreated(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            with _patch_clean_env(home, root / "bin"):
                build_backend_container().store_location.use_store("~/hq", create=True)
                (home / "hq").rename(home / "unmounted")

                with self.assertRaises(StoreUnavailableError):
                    build_backend_container()
                self.assertFalse((home / "hq").exists())

                repair = build_backend_container(allow_missing_store=True)
                self.assertFalse((home / "hq").exists())
                repair.store_location.use_store(repair.paths.default_data_dir)
                self.assertEqual(build_backend_container().paths.store_source, "default")

    def test_setup_store_moves_or_adopts(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            with _patch_clean_env(home, root / "bin"):
                container = build_backend_container()
                self.assertTrue(container.store_location.needs_setup())
                self.assertEqual(container.store_location.setup_store("~/fresh").mode, "move")

                synced = home / "synced"
                (synced / "skills" / "one").mkdir(parents=True)
                result = container.rebuild().store_location.setup_store(synced)
                self.assertEqual(result.mode, "use")
                self.assertFalse(container.rebuild().store_location.needs_setup())

    def test_a_store_holding_only_agents_is_not_empty(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            with _patch_clean_env(home, root / "bin"):
                container = build_backend_container()
                (container.paths.agents_root / "a.md").write_text("x", encoding="utf-8")
                self.assertFalse(container.store_location.needs_setup())

    def test_move_store_validation_and_rollback(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            bin_dir = root / "bin"
            (home / ".harnessam").mkdir(parents=True, exist_ok=True)
            with _patch_clean_env(home, bin_dir):
                container = build_backend_container()
                store_dir = container.paths.data_dir

                # Same directory -> 400
                with self.assertRaises(MutationError) as ctx:
                    container.store_location.move_store("~/.harnessam")
                self.assertEqual(ctx.exception.status, 400)

                # Nested inside current store -> 400
                with self.assertRaises(MutationError) as ctx:
                    container.store_location.move_store("~/.harnessam/sub")
                self.assertEqual(ctx.exception.status, 400)

                # Parent of current store -> 400
                with self.assertRaises(MutationError) as ctx:
                    container.store_location.move_store("~")
                self.assertEqual(ctx.exception.status, 400)

                # Regular file destination -> 400
                file_dest = root / "not-a-dir"
                file_dest.write_text("file", encoding="utf-8")
                with self.assertRaises(MutationError) as ctx:
                    container.store_location.move_store(file_dest)
                self.assertEqual(ctx.exception.status, 400)

                # Non-empty directory -> 409
                non_empty = home / "hq" / "harness"
                non_empty.mkdir(parents=True, exist_ok=True)
                (non_empty / "existing.txt").write_text("hello", encoding="utf-8")
                with self.assertRaises(MutationError) as ctx:
                    container.store_location.move_store(non_empty)
                self.assertEqual(ctx.exception.status, 409)

                # Rollback on copy failure leaves destination clean and old store intact
                (store_dir / "settings.json").write_text("{}", encoding="utf-8")
                fresh_dest = home / "hq" / "fresh"
                with mock.patch(
                    "harness_asset_manager.application.settings.store_location._rewrite_bindings_ledger",
                    side_effect=OSError("disk full"),
                ):
                    with self.assertRaises(MutationError) as ctx:
                        container.store_location.move_store(fresh_dest)
                    self.assertEqual(ctx.exception.status, 500)
                self.assertFalse(fresh_dest.exists())
                self.assertTrue((store_dir / "settings.json").is_file())
                self.assertFalse(container.paths.store_config_path.exists())

    def test_move_store_keeps_old_files_when_symlink_repoint_fails(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            bin_dir = root / "bin"
            (home / ".claude" / "skills").mkdir(parents=True, exist_ok=True)
            bin_dir.mkdir(parents=True, exist_ok=True)
            write_cli_stub(bin_dir / "claude", "claude")
            with _patch_clean_env(home, bin_dir):
                container = build_backend_container()
                skill_src = seed_skill_package(home / "dl", "my-skill", "My Skill")
                dest_pkg = container.skills_store.ingest(
                    source_path=skill_src,
                    declared_name="My Skill",
                    source_kind="local",
                    source_locator="local:my-skill",
                )
                container.skills_mutations.enable_managed_package(dest_pkg, "claude")

                target_dir = home / "hq" / "harness"
                with mock.patch(
                    "harness_asset_manager.application.settings.store_location._atomic_replace_symlink",
                    side_effect=OSError("permission denied"),
                ):
                    result = container.store_location.move_store(target_dir)

                self.assertEqual(len(result.failed_links), 1)
                self.assertTrue(result.warnings)
                # Old store files kept so existing links stay valid
                self.assertTrue((container.paths.skills_store_root / "my-skill" / "SKILL.md").is_file())
                self.assertTrue((target_dir / "skills" / "my-skill" / "SKILL.md").is_file())

    def test_use_store_and_env_locking(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            bin_dir = root / "bin"
            home.mkdir(parents=True, exist_ok=True)
            bin_dir.mkdir(parents=True, exist_ok=True)
            with _patch_clean_env(home, bin_dir):
                container = build_backend_container()
                old_store = container.paths.data_dir
                (old_store / "settings.json").write_text('{"disabledHarnesses": ["agy"]}', encoding="utf-8")
                BootstrapDismissalStore(container.paths.state_dir).dismiss()
                self.assertTrue(BootstrapDismissalStore(container.paths.state_dir).is_dismissed())

                # Missing path with create=False -> 400
                missing = home / "hq" / "missing"
                with self.assertRaises(MutationError) as ctx:
                    container.store_location.use_store(missing, create=False)
                self.assertEqual(ctx.exception.status, 400)

                # Missing path with create=True -> created + warning
                created_res = container.store_location.use_store(missing, create=True)
                self.assertTrue(missing.is_dir())
                self.assertTrue((missing / ".gitignore").is_file())
                self.assertTrue(created_res.warnings)
                self.assertFalse(BootstrapDismissalStore(container.paths.state_dir).is_dismissed())
                # Old store untouched
                self.assertTrue((old_store / "settings.json").is_file())

                # Existing populated store -> no empty-store warning
                populated = home / "hq" / "synced"
                populated.mkdir(parents=True, exist_ok=True)
                (populated / "skills-manifest.json").write_text('{"entries": []}', encoding="utf-8")
                used_res = container.store_location.use_store(populated)
                self.assertEqual(used_res.warnings, ())

                # Locked by STORE_DIR_ENV -> 409
                env_container = build_backend_container({STORE_DIR_ENV: str(populated)})
                self.assertFalse(env_container.store_location.inspect().can_change)
                with self.assertRaises(MutationError) as ctx:
                    env_container.store_location.move_store(home / "other")
                self.assertEqual(ctx.exception.status, 409)

                # Locked by STATE_DIR_ENV -> 409
                state_container = build_backend_container({STATE_DIR_ENV: str(root / "isolated")})
                self.assertFalse(state_container.store_location.inspect().can_change)
                with self.assertRaises(MutationError) as ctx:
                    state_container.store_location.use_store(populated)
                self.assertEqual(ctx.exception.status, 409)


if __name__ == "__main__":
    unittest.main()
