from __future__ import annotations

import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from urllib.request import Request, urlopen

from harness_asset_manager.api.deps import USER_STORE_REVISION_HEADER
from harness_asset_manager.application.agents.ledger import (
    AgentBindingLedger,
    build_record,
)
from harness_asset_manager.application.agents.store import AgentStore
from harness_asset_manager.application.projects.registry import ProjectRegistry
from harness_asset_manager.application.settings.store_location import (
    StoreLocationService,
)
from harness_asset_manager.application.skills.mutations import SkillsMutationService
from harness_asset_manager.application.skills.store import SkillStore
from harness_asset_manager.application.slash_commands.store import SlashCommandStore
from harness_asset_manager.atomic_files import file_lock
from harness_asset_manager.env_names import STORE_DIR_ENV
from harness_asset_manager.paths import APP_NAME
from harness_asset_manager.runtime.server import serve_in_thread
from harness_asset_manager.store_config import save_configured_store_dir
from tests.support.app_harness import AppTestHarness
from tests.support.fake_home import seed_skill_package

_DEMO_SKILL = "/api/skills/shared:demo"


def _revision_headers(base_url: str, path: str) -> dict[str, str]:
    with urlopen(Request(f"{base_url}{path}?snapshot=true"), timeout=5) as response:
        return {USER_STORE_REVISION_HEADER: response.headers[USER_STORE_REVISION_HEADER]}


class StoreLocationApiTests(unittest.TestCase):
    def test_guarded_skill_save_refuses_out_of_band_switch_and_move_back(self) -> None:
        with AppTestHarness() as harness:
            first_store = harness.container.paths.data_dir
            second_store = harness.spec.root / "second-store"
            harness.post_json("/api/skills", {"name": "Demo", "description": "Demo skill", "body": "Store A"})
            first_document = first_store / "skills" / "demo" / "SKILL.md"
            first_bytes = first_document.read_bytes()
            source = seed_skill_package(harness.spec.root / "downloads", "demo", "Demo", body="Store B")
            SkillStore(second_store / "skills", manifest_path=second_store / "skills-manifest.json").ingest(
                source_path=source,
                declared_name="Demo",
                source_kind="github",
                source_locator="github:example/demo",
                source_ref="main",
            )
            second_document = second_store / "skills" / "demo" / "SKILL.md"
            second_bytes = second_document.read_bytes()
            first_revision = _revision_headers(harness.base_url, _DEMO_SKILL)
            self.assertRegex(first_revision[USER_STORE_REVISION_HEADER], r"^[0-9a-f]{64}$")
            with urlopen(f"{harness.base_url}{_DEMO_SKILL}", timeout=5) as response:
                self.assertNotIn(USER_STORE_REVISION_HEADER, response.headers)

            save_configured_store_dir(harness.container.paths.store_config_path, second_store, home=harness.spec.home)
            draft = {"body": "Draft from A"}
            rejected = harness.put_json(f"{_DEMO_SKILL}/document", draft, headers=first_revision, expected_status=409)
            self.assertEqual(rejected["code"], "stale_preview")
            harness.get_json(f"{_DEMO_SKILL}?snapshot=true", expected_status=409)
            self.assertEqual(first_document.read_bytes(), first_bytes)
            self.assertEqual(second_document.read_bytes(), second_bytes)

            # Legacy writes still hot-reload and can update the newly active store.
            harness.put_json(f"{_DEMO_SKILL}/document", {"body": "Legacy write in B"})
            second_revision = _revision_headers(harness.base_url, _DEMO_SKILL)
            self.assertNotEqual(first_revision, second_revision)
            rejected = harness.put_json(f"{_DEMO_SKILL}/document", draft, headers=first_revision, expected_status=409)
            self.assertEqual(rejected["code"], "stale_preview")
            harness.put_json(f"{_DEMO_SKILL}/document", {"body": "Draft from B"}, headers=second_revision)
            self.assertIn(b"Draft from B", second_document.read_bytes())

            harness.put_json("/api/settings/store", {"mode": "use", "path": str(first_store)})
            rejected = harness.put_json(f"{_DEMO_SKILL}/document", draft, headers=first_revision, expected_status=409)
            self.assertEqual(rejected["code"], "stale_preview")
            self.assertEqual(first_document.read_bytes(), first_bytes)

    def test_agent_command_and_config_mutations_accept_snapshot_revision(self) -> None:
        with AppTestHarness() as harness:
            config = harness.spec.home / ".claude" / "settings.json"
            config.write_text('{"theme":"dark"}\n')
            harness.post_json("/api/agents", {"name": "Demo", "description": "Agent", "prompt": "Old"})
            harness.post_json("/api/slash-commands", {"name": "demo", "description": "Command", "prompt": "Old"})
            config_diff = "/api/configs/claude/diff"
            revision = _revision_headers(harness.base_url, config_diff)
            self.assertEqual(_revision_headers(harness.base_url, "/api/agents/demo"), revision)
            self.assertEqual(_revision_headers(harness.base_url, "/api/slash-commands/demo"), revision)

            stale = {USER_STORE_REVISION_HEADER: "invalid"}
            updates = (
                ("/api/agents/demo", {"prompt": "New"}),
                ("/api/slash-commands/demo", {"description": "Command", "prompt": "New"}),
            )
            with patch.object(ProjectRegistry, "publication_lock", side_effect=AssertionError("registry lock")):
                for path, draft in updates:
                    rejected = harness.put_json(path, draft, headers=stale, expected_status=409)
                    self.assertEqual(rejected["code"], "stale_preview")
                    self.assertEqual(harness.get_json(f"{path}?snapshot=true")["prompt"], "Old")
                    harness.put_json(path, draft, headers=revision)
                    self.assertEqual(harness.get_json(f"{path}?snapshot=true")["prompt"], "New")

                harness.post_json("/api/configs/claude/enable", headers=revision)
                config.write_text('{"theme":"light"}\n')
                diff_revision = _revision_headers(harness.base_url, config_diff)
                for action in ("enable", "restore", "disable"):
                    rejected = harness.post_json(f"/api/configs/claude/{action}", headers=stale, expected_status=409)
                    self.assertEqual(rejected["code"], "stale_preview")
                self.assertIn('"light"', config.read_text())
                harness.post_json("/api/configs/claude/restore", headers=diff_revision)
                self.assertIn('"dark"', config.read_text())
                harness.post_json("/api/configs/claude/disable", headers=diff_revision)

    def test_guarded_command_save_keeps_binding_added_after_review(self) -> None:
        with AppTestHarness() as harness:
            path = "/api/slash-commands/demo"
            harness.post_json("/api/slash-commands", {
                "name": "demo", "description": "Command", "prompt": "Old", "targets": ["claude"],
            })
            revision = _revision_headers(harness.base_url, path)
            harness.post_json(f"{path}/sync", {"targets": ["claude", "codex"]})
            codex = harness.spec.home / ".codex" / "prompts" / "demo.md"
            claude = harness.spec.home / ".claude" / "commands" / "demo.md"
            draft = {
                "description": "Command", "prompt": "New prompt\n\n$ARGUMENTS", "preserveTargets": True,
                "metadata": [{"key": "allowed-tools", "value": "Bash"}],
            }
            result = harness.put_json(path, draft, headers=revision)
            self.assertTrue(result["ok"])
            self.assertEqual({item["target"] for item in result["sync"]}, {"claude", "codex"})
            expected = b'---\ndescription: "Command"\nallowed-tools: Bash\n---\n\nNew prompt\n\n$ARGUMENTS\n'
            self.assertEqual(codex.read_bytes(), expected)
            self.assertEqual(claude.read_bytes(), expected)

            save_configured_store_dir(
                harness.container.paths.store_config_path, harness.spec.root / "second-store", home=harness.spec.home,
            )
            store_document = harness.container.slash_command_store.command_path("demo")
            ledger = harness.container.slash_command_sync_state.path
            before = [file.read_bytes() for file in (store_document, ledger, codex, claude)]
            rejected = harness.put_json(
                path, {**draft, "prompt": "Stale draft"}, headers=revision, expected_status=409,
            )
            self.assertEqual(rejected["code"], "stale_preview")
            self.assertEqual([file.read_bytes() for file in (store_document, ledger, codex, claude)], before)

    def test_concurrent_command_get_preserves_guarded_draft_and_external_edit(self) -> None:
        with AppTestHarness() as harness, ThreadPoolExecutor(max_workers=2) as callers:
            path = "/api/slash-commands/demo"
            harness.post_json("/api/slash-commands", {
                "name": "demo", "description": "Command", "prompt": "Old", "targets": ["claude"],
            })
            revision = _revision_headers(harness.base_url, path)
            harness.put_json("/api/settings/auto-adopt/slash_commands", {"enabled": True})
            ledger = harness.container.slash_command_sync_state
            record = ledger.load()["demo"]["claude"]
            external = b"---\ndescription: Command\n---\n\nExternal edit\n"
            record.path.write_bytes(external)
            save_locked, repair_waiting, release_save = Event(), Event(), Event()
            update = SlashCommandStore.update_command

            def pause_save(store, name, **kwargs):
                if kwargs["prompt"] == "New draft":
                    save_locked.set()
                    self.assertTrue(release_save.wait(5))
                return update(store, name, **kwargs)

            @contextmanager
            def observe_repair_lock(lock_path):
                self.assertEqual(lock_path, ledger.publication_lock_path)
                repair_waiting.set()
                with file_lock(lock_path):
                    yield

            with (
                patch.object(SlashCommandStore, "update_command", pause_save),
                patch(
                    "harness_asset_manager.application.slash_commands.review_resolver.file_lock", observe_repair_lock,
                ),
            ):
                save = callers.submit(harness.put_json, path, {
                    "description": "Command", "prompt": "New draft", "preserveTargets": True,
                }, headers=revision)
                try:
                    self.assertTrue(save_locked.wait(5))
                    read = callers.submit(harness.get_json, path)
                    self.assertTrue(repair_waiting.wait(5))
                finally:
                    release_save.set()
                saved = save.result(timeout=5)
                command = read.result(timeout=5)

            self.assertFalse(saved["ok"])
            self.assertEqual(saved["sync"][0]["status"], "blocked_modified_file")
            self.assertEqual(saved["command"]["prompt"], "New draft")
            self.assertEqual(command["prompt"], "New draft")
            self.assertEqual(harness.container.slash_command_store.require_command("demo").prompt, "New draft")
            self.assertEqual(record.path.read_bytes(), external)
            self.assertEqual(ledger.load()["demo"]["claude"], record)
            self.assertNotIn("auto_repair", {event["operation"] for event in harness.container.mutation_audit.read_recent()})

    def test_guarded_save_refuses_replaced_store_root_and_server_restart(self) -> None:
        with AppTestHarness() as harness:
            harness.post_json("/api/skills", {"name": "Demo", "description": "Demo skill", "body": "Original store"})
            original_revision = _revision_headers(harness.base_url, _DEMO_SKILL)
            root = harness.container.paths.data_dir
            previous = root.with_name("previous-store")
            root.rename(previous)
            root.mkdir()
            rejected = harness.put_json(
                f"{_DEMO_SKILL}/document", {"body": "old"}, headers=original_revision, expected_status=409,
            )
            self.assertEqual(rejected["code"], "stale_preview")
            harness.get_json(f"{_DEMO_SKILL}?snapshot=true", expected_status=409)
            self.assertEqual(list(root.iterdir()), [])
            root.rmdir()
            previous.rename(root)

            # A new server builds a new generation even with the same physical root.
            harness.server.stop()
            harness.server = serve_in_thread(harness.container.rebuild())
            harness.base_url, harness.api_token = harness.server.base_url, harness.server.api_token
            rejected = harness.put_json(
                f"{_DEMO_SKILL}/document", {"body": "old"}, headers=original_revision, expected_status=409,
            )
            self.assertEqual(rejected["code"], "stale_preview")
            new_revision = _revision_headers(harness.base_url, _DEMO_SKILL)
            harness.put_json(f"{_DEMO_SKILL}/document", {"body": "new"}, headers=new_revision)

    def test_relocation_waits_until_guarded_skill_save_finishes(self) -> None:
        with AppTestHarness() as harness, ThreadPoolExecutor(max_workers=2) as callers:
            harness.post_json("/api/skills", {"name": "Demo", "description": "Demo skill", "body": "Original"})
            revision = _revision_headers(harness.base_url, _DEMO_SKILL)
            destination = harness.spec.root / "new-store"
            update = SkillsMutationService.update_skill_document
            use = StoreLocationService.use_store
            writing, relocating, finish_write = Event(), Event(), Event()

            def hold_write(*args, **kwargs):
                writing.set()
                if not finish_write.wait(timeout=5):
                    raise AssertionError("timed out waiting to release the draft save")
                return update(*args, **kwargs)

            def observe_relocation(service, *args, **kwargs):
                relocating.set()
                return use(service, *args, **kwargs)

            with (
                patch.object(SkillsMutationService, "update_skill_document", hold_write),
                patch.object(StoreLocationService, "use_store", observe_relocation),
            ):
                saving = callers.submit(
                    harness.put_json, f"{_DEMO_SKILL}/document", {"body": "Saved in A"}, headers=revision,
                )
                try:
                    self.assertTrue(writing.wait(timeout=5))
                    with self.assertRaises(TimeoutError):
                        with file_lock(harness.container.paths.state_dir / "store-relocate.lock", timeout=0):
                            pass
                    switching = callers.submit(
                        harness.put_json, "/api/settings/store",
                        {"mode": "use", "path": str(destination), "create": True},
                    )
                    self.assertTrue(relocating.wait(timeout=5))
                    self.assertFalse(destination.exists())
                finally:
                    finish_write.set()
                self.assertTrue(saving.result(timeout=5)["ok"])
                self.assertTrue(switching.result(timeout=5)["ok"])

            original = harness.container.paths.data_dir / "skills" / "demo" / "SKILL.md"
            self.assertIn(b"Saved in A", original.read_bytes())
            self.assertFalse((destination / "skills" / "demo").exists())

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
