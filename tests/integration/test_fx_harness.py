from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from harness_asset_manager.application.bootstrap.applier import BootstrapApplier
from harness_asset_manager.application.bootstrap.planner import BootstrapPlanner
from harness_asset_manager.application.hooks.store import HookSpec
from harness_asset_manager.application.mcp.store import McpServerSpec, McpSource
from harness_asset_manager.application.permissions.store import PermissionSpec
from harness_asset_manager.errors import MutationError
from tests.support.app_harness import AppTestHarness
from tests.support.fake_home import FakeHomeSpec, seed_skill_package, write_cli_stub


def seed_fx(spec: FakeHomeSpec) -> None:
    write_cli_stub(spec.bin_dir / "fx", "fx")


class FxHarnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ, {"FX_HOME": ""}))

    def test_detection_and_catalog_visibility(self) -> None:
        for installed in (False, True):
            with self.subTest(installed=installed), AppTestHarness(fixture_factory=seed_fx if installed else None) as ham:
                settings = ham.get_json("/api/settings")
                fx = next(row for row in settings["harnesses"] if row["harness"] == "fx")
                self.assertEqual(fx["installed"], installed)
                self.assertNotIn("fx", {row["id"] for row in ham.get_json("/api/slash-commands")["targets"]})
                self.assertEqual("fx" in {row["harness"] for row in ham.get_json("/api/agents")["columns"]}, installed)
                ham.put_json("/api/settings/harnesses/fx/support", {"enabled": False})
                self.assertNotIn("fx", {row["harness"] for row in ham.get_json("/api/skills")["harnessColumns"]})
                for route in ("/api/agents", "/api/mcp/servers", "/api/hooks", "/api/permissions"):
                    self.assertNotIn("fx", {row["harness"] for row in ham.get_json(route)["columns"]})

    def test_invalid_fx_home_does_not_fall_back_to_the_default_profile(self) -> None:
        with AppTestHarness(fixture_factory=seed_fx, env_overrides={"FX_HOME": "relative"}) as ham:
            status = next(row for row in ham.get_json("/api/settings")["harnesses"] if row["harness"] == "fx")
            self.assertFalse(status["installed"])
            ham.post_json("/api/configs/fx/enable", expected_status=404)
            self.assertFalse((ham.spec.home / ".fx").exists())

    def test_configs_capture_only_portable_settings_under_fx_home(self) -> None:
        override = {"FX_HOME": "/unused"}

        def seed(spec: FakeHomeSpec) -> None:
            seed_fx(spec)
            override["FX_HOME"] = str(spec.root / "fx-profile")

        with AppTestHarness(fixture_factory=seed, env_overrides=override) as ham:
            profile = Path(override["FX_HOME"])
            profile.mkdir(exist_ok=True)
            settings = profile / "settings.json"
            settings.write_text('''{
  "fast_mode": true,
  "permission_mode": "ask",
  "permission": {"bash": {"git status": "allow"}},
  "providers": {"local": {"base_url": "http://localhost:8080"}},
  "experimental": {"hooks": true},
  "workspaces": {"/other/project": {"fast_mode": false}}
}
''')
            ham.post_json("/api/configs/fx/enable")
            fx = ham.get_json("/api/configs/")["fx"]
            self.assertEqual(fx["sourceFile"], str(settings))
            self.assertEqual(fx["preferences"], {"fast_mode": True})
            settings.write_text(settings.read_text().replace('"fast_mode": true', '"fast_mode": false').replace('"ask"', '"auto"'))
            ham.post_json("/api/configs/fx/restore")
            restored = json.loads(settings.read_text())
            self.assertTrue(restored["fast_mode"])
            self.assertEqual(restored["permission_mode"], "auto")
            self.assertEqual(restored["permission"], {"bash": {"git status": "allow"}})
            self.assertFalse((ham.spec.home / ".fx" / "settings.json").exists())

    def test_compatible_skills_are_observed_but_not_modified_by_fx(self) -> None:
        def seed(spec: FakeHomeSpec) -> None:
            seed_fx(spec)
            seed_skill_package(spec.claude_root, "claude-sighting", "claude-sighting")
            seed_skill_package(spec.codex_root, "agents-sighting", "agents-sighting")
            outside = seed_skill_package(spec.root, "outside", "outside")
            (spec.claude_root / "outside").symlink_to(outside)

        with AppTestHarness(fixture_factory=seed) as ham:
            adapter = ham.container.skills_read_models.require_enabled_adapter("fx")
            sightings = {row.package.declared_name: row.scope for row in adapter.scan().skills}
            self.assertEqual(sightings, {"claude-sighting": "claude-compat", "agents-sighting": "agents-compat"})
            with self.assertRaises(MutationError):
                adapter.remove_local_copy(ham.spec.claude_root / "claude-sighting")
            adapter.disable_shared_package("agents-sighting")
            self.assertTrue((ham.spec.codex_root / "agents-sighting" / "SKILL.md").is_file())

    def test_compatibility_sighting_does_not_create_an_fx_auto_adopt_binding(self) -> None:
        def seed(spec: FakeHomeSpec) -> None:
            seed_fx(spec)
            seed_skill_package(spec.claude_root, "user-skill", "User Skill")
            fx_home = spec.home / ".fx"
            fx_home.mkdir()
            (fx_home / "settings.json").write_text(json.dumps({"skill_symlink_authorities": [str(spec.skills_store_root)]}))

        with AppTestHarness(fixture_factory=seed) as ham:
            ham.put_json("/api/settings/auto-adopt/skills", {"enabled": True})
            rows = ham.get_json("/api/skills")["rows"]
            self.assertEqual([(row["name"], row["displayStatus"]) for row in rows], [("User Skill", "Managed")])
            self.assertTrue((ham.spec.claude_root / "user-skill").is_symlink())
            cell = next(cell for cell in rows[0]["cells"] if cell["harness"] == "fx")
            self.assertEqual(cell["state"], "found")
            self.assertFalse(cell["interactive"])
            self.assertFalse((ham.spec.home / ".fx" / "skills" / "user-skill").exists())

    def test_native_skills_and_profiles_are_materialized_and_protect_edits(self) -> None:
        with AppTestHarness(fixture_factory=seed_fx) as ham:
            source = seed_skill_package(ham.spec.root, "verify-fx", "verify-fx", support_files={"refs/a.md": "Reference"})
            container = ham.container
            package = container.skills_read_models.store.ingest(
                source_path=source, declared_name="verify-fx", source_kind="centralized", source_locator="centralized:verify-fx",
            )
            container.skills_mutations.enable_managed_package(package, "fx")
            skill = ham.spec.home / ".fx" / "skills" / package.name
            self.assertFalse(skill.is_symlink())
            self.assertEqual((skill / "refs/a.md").read_text(), "Reference")
            ham.post_json("/api/agents", {
                "name": "Review FX", "description": "Reviews code", "prompt": "Review it.", "harnesses": ["fx"],
            })
            profile = ham.spec.home / ".fx" / "agents" / "review-fx"
            self.assertEqual(json.loads((profile / "profile.json").read_text())["description"], "Reviews code")
            self.assertEqual((profile / "prompt.md").read_text().strip(), "Review it.")
            actions = BootstrapPlanner.from_container(container).plan().actions
            self.assertEqual({(a.family, a.reason) for a in actions if a.harness == "fx"}, {
                ("skills", "already-linked"), ("agents", "already-linked"),
            })
            shutil.rmtree(skill)
            shutil.rmtree(profile)
            missing = [a for a in BootstrapPlanner.from_container(container).plan().actions if a.harness == "fx"]
            self.assertEqual({a.action for a in missing}, {"link"})
            results = BootstrapApplier(container).apply(missing)
            self.assertEqual([result.status for result in results], ["applied", "applied"], results)
            self.assertEqual((profile / "prompt.md").read_text().strip(), "Review it.")
            self.assertEqual((skill / "refs/a.md").read_text(), "Reference")
            (skill / "refs/a.md").write_text("Only local")
            (profile / "prompt.md").write_text("Only local")
            adapter = container.skills_read_models.require_enabled_adapter("fx")
            with self.assertRaisesRegex(MutationError, "edited outside HAM"):
                adapter.enable_shared_package(package)
            with self.assertRaisesRegex(MutationError, "edited outside HAM"):
                adapter.disable_shared_package(package.name)
            with self.assertRaisesRegex(MutationError, "edited outside HAM"):
                container.agents_mutations.disable("review-fx", "fx")
            self.assertEqual((profile / "prompt.md").read_text(), "Only local")
            self.assertEqual((skill / "refs/a.md").read_text(), "Only local")

    def test_profile_adoption_preserves_native_options_and_unmanage_keeps_both_files(self) -> None:
        with AppTestHarness(fixture_factory=seed_fx) as ham:
            profile = ham.spec.home / ".fx" / "agents" / "native-profile"
            profile.mkdir(parents=True)
            raw = '{"description":"Native profile", "tools":["read_file"], "mcp_servers": [], "prompt":"append"}\n'
            (profile / "profile.json").write_text(raw)
            (profile / "prompt.md").write_text("Review it.\n")
            mutations = ham.container.agents_mutations
            self.assertEqual(mutations.adopt("fx/native-profile"), "native-profile")
            self.assertEqual((profile / "profile.json").read_text(), raw)
            self.assertIn("fxProfile", ham.container.agents_store.path_for("native-profile").read_text())
            self.assertTrue(mutations.unmanage("native-profile")["ok"])
            self.assertEqual(sorted(path.name for path in profile.iterdir()), ["profile.json", "prompt.md"])

    def test_native_mcp_hooks_and_deny_rules_round_trip(self) -> None:
        with AppTestHarness(fixture_factory=seed_fx) as ham:
            self._configure_native(ham)
            root = ham.spec.home / ".fx"
            settings = root / "settings.json"
            self.assertEqual(json.loads(settings.read_text())["permission"], {
                "bash": {"git status": "allow", "git push *": "deny"},
            })
            untouched = (root / "hooks.json").read_text()
            self.assertIn("user-stop", untouched)
            container = ham.container
            mcp = container.mcp_read_models.require_enabled_adapter("fx")
            with self.assertRaisesRegex(MutationError, "legacy SSE"):
                mcp.enable_server(McpServerSpec("legacy", "Legacy", McpSource.manual("legacy"), "sse", url="https://example.invalid/sse"))
            self.assertNotIn("legacy", (root / "mcp.json").read_text())
            container.permissions_mutations.disable_permission("no-push", "fx")
            self.assertEqual(json.loads(settings.read_text())["permission"], {"bash": {"git status": "allow"}})
            container.hooks_mutations.disable_hook("fx-lint", "fx")
            self.assertIn("user-stop", (root / "hooks.json").read_text())
            self.assertNotIn("fx-lint", (root / "hooks.json").read_text())

    def _configure_native(self, ham: AppTestHarness) -> None:
        root = ham.spec.home / ".fx"
        root.mkdir(exist_ok=True)
        (root / "settings.json").write_text('''{
  "fast_mode": true,
  "permission_mode": "ask",
  "experimental": {"hooks": true},
  "permission": {"bash": {"git status": "allow"}}
}
''', encoding="utf-8")
        (root / "hooks.json").write_text('''{
  "hooks": {"Stop": [{"hooks": [{"type": "command", "id": "user-stop", "command": ["/bin/true"]}]}]}
}
''', encoding="utf-8")
        container = ham.container
        container.hooks_store.upsert_managed(HookSpec("fx-lint", "pre_tool_use", "/bin/true", match="shell"))
        container.hooks_mutations.enable_hook("fx-lint", "fx")
        container.permissions_store.upsert_managed(PermissionSpec("no-push", "deny", "shell", "git push *"))
        container.permissions_mutations.enable_permission("no-push", "fx")
        container.mcp_read_models.require_enabled_adapter("fx").enable_server(
            McpServerSpec("fx-probe", "fx probe", McpSource.manual("fx-probe"), "stdio", command="/bin/true"),
        )

    @unittest.skipUnless(os.getenv("HAM_TEST_FX"), "set HAM_TEST_FX to an absolute path to the real fx CLI")
    def test_live_fx_accepts_generated_files_without_model_or_tool_calls(self) -> None:
        with AppTestHarness(fixture_factory=seed_fx) as ham:
            self._configure_native(ham)
            root = ham.spec.home / ".fx"
            seed_skill_package(ham.spec.claude_root, "compat-probe", "compat-probe", description="Read-only compatibility probe")
            source = seed_skill_package(ham.spec.root, "native-probe", "native-probe", description="Read-only native probe")
            ham.container.skills_read_models.require_enabled_adapter("fx").enable_shared_package(source)
            ham.post_json("/api/agents", {
                "name": "Smoke Reviewer", "description": "Reviews smoke tests", "prompt": "Review it.", "harnesses": ["fx"],
            })
            work = ham.spec.root / "workspace"
            work.mkdir()
            env = {"HOME": str(ham.spec.home), "FX_HOME": str(root), "PATH": "/usr/bin:/bin", "TERM": "dumb"}

            def run(*args: str) -> str:
                result = subprocess.run([os.environ["HAM_TEST_FX"], *args], cwd=work, env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, f"{args}: {result.stdout}\n{result.stderr}")
                return result.stdout

            doctor = json.loads(run("doctor", "config", "skills", "--json"))
            self.assertEqual(doctor["fail_count"], 0)
            self.assertEqual(doctor["warn_count"], 0, doctor)
            self.assertIn("fx-lint", run("hook", "list"))
            self.assertIn("fx-probe", run("mcp", "list", "--json"))
            self.assertIn("git push *", run("permissions", "--json"))
            self.assertIn("true", run("config", "get", "fast_mode", "--json"))
            profiles = subprocess.run([os.environ["HAM_TEST_FX"], "--profile", "no-such-profile"],
                                      cwd=work, env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(profiles.returncode, 1)
            self.assertIn("smoke-reviewer", profiles.stderr)
