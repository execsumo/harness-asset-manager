from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from harness_asset_manager.application.agents.ledger import (
    AgentBindingLedger,
    build_record,
)
from harness_asset_manager.application.agents.store import AgentStore
from harness_asset_manager.application.skills.store import SkillStore
from harness_asset_manager.env_names import STORE_DIR_ENV
from harness_asset_manager.paths import APP_NAME
from harness_asset_manager.store_config import save_configured_store_dir
from tests.support.app_harness import AppTestHarness
from tests.support.fake_home import seed_skill_package


class StoreLocationApiTests(unittest.TestCase):
    def test_get_settings_and_put_store_move_hot_reloads_running_server(self) -> None:
        with AppTestHarness(mixed=True) as harness:
            settings = harness.get_json("/api/settings")
            storage = settings["storage"]
            default_store = harness.spec.xdg_data_home / APP_NAME
            store_config_path = harness.spec.xdg_config_home / APP_NAME / "store.json"

            self.assertEqual(storage["storeDir"], str(default_store))
            self.assertEqual(storage["defaultStoreDir"], str(default_store))
            self.assertEqual(storage["storeConfigPath"], str(store_config_path))
            self.assertEqual(storage["storeSource"], "xdg")
            self.assertFalse(storage["isCustomStore"])
            self.assertTrue(storage["canChangeStore"])
            self.assertIsNone(storage["changeStoreDisabledReason"])

            # Bind the mixed-fixture skill and create+bind an agent so both families repoint
            harness.post_json("/api/skills/shared:shared-audit/enable", {"harness": "claude"})
            harness.post_json(
                "/api/agents",
                {"name": "Auditor", "description": "audits", "prompt": "audit prompt"},
            )
            harness.post_json("/api/agents/auditor/enable", {"harness": "claude"})

            dest = harness.spec.home / "hq" / "harness"
            relocated = harness.put_json(
                "/api/settings/store",
                {"mode": "move", "path": "~/hq/harness", "create": False},
            )
            self.assertTrue(relocated["ok"])
            self.assertEqual(relocated["mode"], "move")
            self.assertEqual(relocated["previousStoreDir"], str(default_store))
            self.assertEqual(relocated["storeDir"], str(dest))
            self.assertGreaterEqual(relocated["repointedLinks"], 2)
            self.assertEqual(relocated["failedLinks"], [])
            self.assertEqual(relocated["storage"]["storeDir"], str(dest))
            self.assertEqual(relocated["storage"]["storeSource"], "config")
            self.assertTrue(relocated["storage"]["isCustomStore"])
            self.assertEqual(relocated["storage"]["skillsStorePath"], str(dest / "skills"))

            # Verify live HTTP server hot-reloaded without restart
            refreshed_settings = harness.get_json("/api/settings")
            self.assertEqual(refreshed_settings["storage"]["storeDir"], str(dest))
            self.assertTrue(refreshed_settings["storage"]["isCustomStore"])

            skills = harness.get_json("/api/skills")
            shared_audit = next(row for row in skills["rows"] if row["name"] == "Shared Audit")
            self.assertEqual(shared_audit["displayStatus"], "Managed")
            self.assertEqual(
                (harness.spec.claude_root / "shared-audit").resolve(),
                (dest / "skills" / "shared-audit").resolve(),
            )

            agents = harness.get_json("/api/agents")
            auditor = next(entry for entry in agents["entries"] if entry["ref"] == "auditor")
            claude_binding = next(b for b in auditor["bindings"] if b["harness"] == "claude")
            self.assertEqual(claude_binding["state"], "enabled")
            self.assertEqual(
                (harness.spec.home / ".claude" / "agents" / "auditor.md").resolve(),
                (dest / "agents" / "auditor.md").resolve(),
            )

    def test_put_store_use_switches_to_synced_store_resets_dismissal_and_hot_reloads(self) -> None:
        with TemporaryDirectory(prefix="harnessam-synced-") as synced_tmp, AppTestHarness() as harness:
            synced_dir = Path(synced_tmp) / "synced-store"
            skill_src = seed_skill_package(
                Path(synced_tmp) / "downloads",
                "team-skill",
                "Team Skill",
                body="Team body",
            )
            skill_store = SkillStore(synced_dir / "skills", manifest_path=synced_dir / "skills-manifest.json")
            skill_store.ingest(
                source_path=skill_src,
                declared_name="Team Skill",
                source_kind="github",
                source_locator="github:org/team-skill",
                source_ref="main",
            )
            skill_store.record_binding("team-skill", "claude", bound=True)

            agent_store = AgentStore(synced_dir / "agents")
            agent = agent_store.create(name="Synced Bot", description="synced", prompt="synced prompt")
            ledger = AgentBindingLedger(
                synced_dir / "bindings.json",
                home=harness.spec.home,
                store_root=synced_dir,
            )
            ledger.upsert(
                "synced-bot",
                build_record(harness="claude", store_path=agent.path),
            )

            # Dismiss bootstrap on current store before switching
            dismiss_resp = harness.post_json("/api/bootstrap/dismiss")
            self.assertTrue(dismiss_resp["dismissed"])
            self.assertTrue(harness.get_json("/api/bootstrap/plan")["dismissed"])

            relocated = harness.put_json(
                "/api/settings/store",
                {"mode": "use", "path": str(synced_dir), "create": False},
            )
            self.assertTrue(relocated["ok"])
            self.assertEqual(relocated["mode"], "use")
            self.assertEqual(relocated["storeDir"], str(synced_dir))
            self.assertEqual(relocated["bootstrapLinkableCount"], 2)

            plan = harness.get_json("/api/bootstrap/plan")
            self.assertFalse(plan["dismissed"])
            self.assertEqual(plan["linkableCount"], 2)
            self.assertEqual(
                {(a["family"], a["ref"], a["harness"]) for a in plan["actions"]},
                {
                    ("skills", "shared:team-skill", "claude"),
                    ("agents", "synced-bot", "claude"),
                },
            )

    def test_external_store_json_edit_hot_reloads_and_does_not_deadlock_put_store(self) -> None:
        with TemporaryDirectory(prefix="harnessam-ext-") as ext_tmp, AppTestHarness() as harness:
            ext_root = Path(ext_tmp)
            store_two = ext_root / "store-two"
            skill_src = seed_skill_package(
                ext_root / "downloads",
                "external-skill",
                "External Skill",
                body="External body",
            )
            SkillStore(store_two / "skills", manifest_path=store_two / "skills-manifest.json").ingest(
                source_path=skill_src,
                declared_name="External Skill",
                source_kind="github",
                source_locator="github:org/external-skill",
                source_ref="main",
            )

            # Externally write store.json -> next GET hot-reloads automatically
            save_configured_store_dir(
                harness.container.paths.store_config_path,
                store_two,
                home=harness.spec.home,
            )
            skills = harness.get_json("/api/skills")
            self.assertIn("External Skill", [row["name"] for row in skills["rows"]])
            self.assertEqual(harness.get_json("/api/settings")["storage"]["storeDir"], str(store_two))

            # Separate external edit (different path length guarantees stamp size delta)
            # immediately followed by PUT /api/settings/store must reload and succeed without deadlock.
            store_three = ext_root / "store-three-external-edit"
            store_three.mkdir(parents=True, exist_ok=True)
            store_four = ext_root / "store-four"
            save_configured_store_dir(
                harness.container.paths.store_config_path,
                store_three,
                home=harness.spec.home,
            )
            relocated = harness.put_json(
                "/api/settings/store",
                {"mode": "use", "path": str(store_four), "create": True},
            )
            self.assertTrue(relocated["ok"])
            self.assertEqual(relocated["previousStoreDir"], str(store_three))
            self.assertEqual(relocated["storeDir"], str(store_four))
            self.assertEqual(harness.get_json("/api/settings")["storage"]["storeDir"], str(store_four))

    def test_put_store_validation_and_env_lock_errors(self) -> None:
        with AppTestHarness() as harness:
            # Empty path -> 400
            harness.put_json(
                "/api/settings/store",
                {"mode": "move", "path": "   ", "create": False},
                expected_status=400,
            )
            # Nested path -> 400
            nested = harness.container.paths.data_dir / "inside"
            harness.put_json(
                "/api/settings/store",
                {"mode": "move", "path": str(nested), "create": False},
                expected_status=400,
            )
            # Missing store for use without create -> 400
            missing = harness.spec.root / "missing-store"
            harness.put_json(
                "/api/settings/store",
                {"mode": "use", "path": str(missing), "create": False},
                expected_status=400,
            )
            # Non-empty destination for move -> 409
            non_empty = harness.spec.root / "non-empty-dest"
            non_empty.mkdir(parents=True, exist_ok=True)
            (non_empty / "existing.txt").write_text("occupied\n", encoding="utf-8")
            harness.put_json(
                "/api/settings/store",
                {"mode": "move", "path": str(non_empty), "create": False},
                expected_status=409,
            )

        with TemporaryDirectory(prefix="harnessam-env-lock-") as lock_tmp:
            override_dir = Path(lock_tmp) / "env-store"
            override_dir.mkdir(parents=True, exist_ok=True)
            other_dir = Path(lock_tmp) / "other-store"
            with AppTestHarness(env_overrides={STORE_DIR_ENV: str(override_dir)}) as harness:
                storage = harness.get_json("/api/settings")["storage"]
                self.assertEqual(storage["storeDir"], str(override_dir))
                self.assertEqual(storage["storeSource"], "env")
                self.assertFalse(storage["canChangeStore"])
                self.assertTrue(storage["changeStoreDisabledReason"])

                harness.put_json(
                    "/api/settings/store",
                    {"mode": "use", "path": str(other_dir), "create": True},
                    expected_status=409,
                )


if __name__ == "__main__":
    unittest.main()
