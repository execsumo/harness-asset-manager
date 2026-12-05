from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from harness_asset_manager.paths import APP_NAME
from tests.support.app_harness import AppTestHarness


class SlashCommandApiTests(unittest.TestCase):
    def test_shared_tags_survive_unreadable_command_binding(self) -> None:
        with AppTestHarness() as harness:
            harness.put_json("/api/configs/claude/tags", {"tags": ["config-tag"]})
            harness.post_json("/api/slash-commands", {
                "name": "review", "description": "Review", "prompt": "Review", "targets": ["codex"]
            })
            harness.put_json("/api/slash-commands/review/tags", {"tags": ["command-tag"]})
            path = harness.spec.home / ".codex" / "prompts" / "review.md"
            self.assertTrue(path.is_file())
            with patch("harness_asset_manager.application.slash_commands.read_models.hash_file", side_effect=PermissionError("unreadable")):
                tags = harness.get_json("/api/asset-tags/")["tags"]
            self.assertIn("config-tag", tags)
            self.assertIn("command-tag", tags)

    def test_shared_tags_isolate_family_inventory_failures(self) -> None:
        with AppTestHarness() as harness:
            harness.put_json("/api/configs/claude/tags", {"tags": ["config-tag"]})
            harness.post_json("/api/agents", {"name": "Red Team", "description": "d", "prompt": "p"})
            harness.container.asset_tags.set_tags("agents", "red-team", ["agent-tag"])
            sources = (
                (harness.container.skills_queries, "_inventory_snapshot"),
                (harness.container.agents_inventory, "snapshot"),
                (harness.container.slash_command_read_models, "vocabulary_tags"),
                (harness.container.mcp_queries, "_list_snapshot"),
                (harness.container.hooks_queries, "_list_snapshot"),
                (harness.container.permissions_queries, "_list_snapshot"),
            )
            for source, method in sources:
                with self.subTest(family=method), patch.object(source, method, side_effect=OSError("unreadable")):
                    tags = harness.get_json("/api/asset-tags/")["tags"]
                    self.assertIn("config-tag", tags)
            kernel = harness.container.harness_kernel
            bindings_for_family = kernel.bindings_for_family

            def fail_config_bindings(family):
                if family == "configs":
                    raise OSError("unreadable")
                return bindings_for_family(family)

            with patch.object(kernel, "bindings_for_family", side_effect=fail_config_bindings):
                self.assertIn("agent-tag", harness.get_json("/api/asset-tags/")["tags"])

    def test_shared_tags_survive_invalid_command(self) -> None:
        with AppTestHarness() as harness:
            harness.post_json("/api/agents", {"name": "Tagged Agent", "description": "d", "prompt": "p"})
            harness.container.asset_tags.set_tags("agents", "tagged-agent", ["agent-tag"])
            for name in ("broken", "healthy"):
                harness.post_json("/api/slash-commands", {
                    "name": name, "description": name, "prompt": name, "targets": []
                })
                harness.put_json(f"/api/slash-commands/{name}/tags", {"tags": [f"{name}-tag"]})
            harness.container.asset_tags.set_tags("slash_commands", "orphan", ["orphan-tag"])
            harness.container.slash_command_store.command_path("broken").write_text("invalid = [", encoding="utf-8")
            tags = harness.get_json("/api/asset-tags/")["tags"]
            self.assertTrue({"agent-tag", "broken-tag", "healthy-tag"}.issubset(tags))
            self.assertNotIn("orphan-tag", tags)
            harness.get_json("/api/slash-commands", expected_status=400)

    def test_inventory_loads_command_tags_once(self) -> None:
        with AppTestHarness() as harness:
            for name in ("first", "second"):
                harness.post_json("/api/slash-commands", {
                    "name": name, "description": name, "prompt": name, "targets": []
                })
                harness.put_json(f"/api/slash-commands/{name}/tags", {"tags": [name]})
            store = harness.container.asset_tag_store
            with patch.object(store, "load", wraps=store.load) as load:
                data = harness.container.slash_command_read_models.list_commands()
            self.assertEqual(load.call_count, 1)
            self.assertEqual({row["name"]: row["tags"] for row in data["commands"]}, {
                "first": ["first"], "second": ["second"]
            })

    def test_list_starts_empty_with_detected_targets(self) -> None:
        with AppTestHarness() as harness:
            payload = harness.get_json("/api/slash-commands")

            self.assertEqual(payload["commands"], [])
            target_ids = [target["id"] for target in payload["targets"]]
            self.assertEqual(target_ids, ["claude", "codex", "agy", "cursor", "opencode", "hermes"])
            self.assertIn("codex", payload["defaultTargets"])
            self.assertTrue(all("enabled" in target for target in payload["targets"]))
            self.assertTrue(str(harness.spec.xdg_data_home / APP_NAME) in payload["storePath"])

    def test_disabled_harness_is_omitted_without_restart(self) -> None:
        with AppTestHarness() as harness:
            payload = harness.get_json("/api/slash-commands")
            target_ids = [target["id"] for target in payload["targets"]]
            self.assertIn("codex", target_ids)

            harness.put_json("/api/settings/harnesses/codex/support", {"enabled": False})

            updated_payload = harness.get_json("/api/slash-commands")
            updated_target_ids = [target["id"] for target in updated_payload["targets"]]
            self.assertNotIn("codex", updated_target_ids)

    def test_sync_distinguishes_a_disabled_harness_from_an_unknown_one(self) -> None:
        with AppTestHarness() as harness:
            harness.post_json(
                "/api/slash-commands",
                {"name": "audit", "description": "Audit", "prompt": "Audit this"},
            )
            harness.put_json("/api/settings/harnesses/codex/support", {"enabled": False})

            disabled = harness.post_json(
                "/api/slash-commands/audit/sync",
                {"targets": ["codex"]},
                expected_status=400,
            )
            self.assertEqual(disabled["error"], "harness support is disabled: codex")

            # An id that is not a slash-command harness at all never reaches the
            # mutation layer: the request schema's Literal rejects it first. The
            # "unknown slash command target" message is for internal callers only.
            unknown = harness.post_json(
                "/api/slash-commands/audit/sync",
                {"targets": ["nope"]},
                expected_status=422,
            )
            self.assertIn("Input should be", unknown["error"])

    def test_create_update_sync_and_delete_command(self) -> None:
        with AppTestHarness() as harness:
            response = harness.post_json(
                "/api/slash-commands",
                {
                    "name": "code-review",
                    "description": "Review code",
                    "prompt": "Review:\n\n$ARGUMENTS",
                    "targets": ["codex"],
                },
            )

            codex_path = harness.spec.home / ".codex" / "prompts" / "code-review.md"
            self.assertTrue(response["ok"])
            self.assertTrue(codex_path.is_file())
            self.assertIn("$ARGUMENTS", codex_path.read_text(encoding="utf-8"))

            update = harness.put_json(
                "/api/slash-commands/code-review",
                {
                    "description": "Review code carefully",
                    "prompt": "Updated prompt\n$ARGUMENTS",
                    "targets": ["claude"],
                },
            )

            claude_path = harness.spec.home / ".claude" / "commands" / "code-review.md"
            self.assertTrue(update["ok"])
            self.assertFalse(codex_path.exists())
            self.assertTrue(claude_path.is_file())
            state_path = harness.spec.xdg_data_home / APP_NAME / "slash-commands" / "sync-state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(set(state["commands"]["code-review"]), {"claude"})

            harness.put_json("/api/slash-commands/code-review/tags", {"tags": ["command-only"]})
            self.assertIn("command-only", harness.get_json("/api/asset-tags/")["tags"])
            deleted = harness.delete_json("/api/slash-commands/code-review")

            self.assertTrue(deleted["ok"])
            self.assertNotIn("command-only", harness.get_json("/api/asset-tags/")["tags"])
            self.assertFalse(claude_path.exists())
            self.assertFalse(
                (harness.spec.xdg_data_home / APP_NAME / "slash-commands" / "commands" / "code-review.toml").exists()
            )

    def test_manual_file_conflict_is_returned_as_target_failure(self) -> None:
        with AppTestHarness() as harness:
            target = harness.spec.home / ".codex" / "prompts" / "code-review.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("manual", encoding="utf-8")

            response = harness.post_json(
                "/api/slash-commands",
                {
                    "name": "code-review",
                    "description": "Review code",
                    "prompt": "$ARGUMENTS",
                    "targets": ["codex"],
                },
            )

            self.assertFalse(response["ok"])
            self.assertEqual(response["sync"][0]["status"], "blocked_manual_file")
            self.assertEqual(target.read_text(encoding="utf-8"), "manual")

    def test_preserve_targets_with_no_bindings_does_not_select_defaults_or_reconcile(self) -> None:
        with AppTestHarness() as harness:
            path = "/api/slash-commands/code-review"
            harness.post_json("/api/slash-commands", {
                "name": "code-review", "description": "Review code", "prompt": "Old prompt", "targets": [],
            })
            codex = harness.spec.home / ".codex" / "prompts"
            codex.mkdir(parents=True, exist_ok=True)
            unrelated = codex / "unrelated.md"
            unrelated.write_text("---\ndescription: Unrelated\n---\n\nManual prompt\n", encoding="utf-8")
            harness.put_json("/api/settings/auto-adopt/slash_commands", {"enabled": True})

            draft = {"description": "Review code", "prompt": "New prompt", "preserveTargets": True}
            rejected = harness.put_json(path, {**draft, "targets": []}, expected_status=400)
            self.assertIn("explicit targets", rejected["error"])
            self.assertEqual(harness.get_json(f"{path}?snapshot=true")["prompt"], "Old prompt")
            result = harness.put_json(path, draft)

            self.assertTrue(result["ok"])
            self.assertEqual(result["sync"], [])
            self.assertEqual(result["command"]["prompt"], "New prompt")
            self.assertEqual(harness.container.slash_command_sync_state.load(), {})
            self.assertIsNone(harness.container.slash_command_store.get_command("unrelated"))
            self.assertFalse((codex / "code-review.md").exists())
            self.assertFalse((harness.spec.home / ".claude" / "commands" / "code-review.md").exists())

            # Omitted targets still select the legacy defaults without preserveTargets.
            result = harness.put_json(path, {"description": "Review code", "prompt": "Legacy prompt"})
            self.assertTrue(result["ok"])
            self.assertIn("Legacy prompt", (codex / "code-review.md").read_text(encoding="utf-8"))

    def test_preserve_targets_skips_disabled_and_manually_modified_bindings(self) -> None:
        with AppTestHarness() as harness:
            harness.post_json("/api/slash-commands", {
                "name": "code-review", "description": "Review code", "prompt": "Old prompt",
                "targets": ["claude", "codex", "cursor"],
            })
            harness.put_json("/api/settings/harnesses/claude/support", {"enabled": False})
            ledger = harness.container.slash_command_sync_state
            before = ledger.load()["code-review"]
            disabled = before["claude"].path
            disabled_bytes = disabled.read_bytes()
            manual = before["cursor"].path
            manual.write_text("Manual edit", encoding="utf-8")

            result = harness.put_json("/api/slash-commands/code-review", {
                "description": "Review code", "prompt": "New prompt", "preserveTargets": True,
            })

            self.assertFalse(result["ok"])
            self.assertEqual({item["target"]: item["status"] for item in result["sync"]}, {
                "codex": "synced", "cursor": "blocked_modified_file",
            })
            self.assertIn(b"New prompt", before["codex"].path.read_bytes())
            self.assertEqual(disabled.read_bytes(), disabled_bytes)
            self.assertEqual(manual.read_text(encoding="utf-8"), "Manual edit")
            after = ledger.load()["code-review"]
            self.assertEqual(set(after), set(before))
            self.assertEqual(after["claude"], before["claude"])
            self.assertEqual(after["cursor"], before["cursor"])

    def test_invalid_name_returns_error_payload(self) -> None:
        with AppTestHarness() as harness:
            payload = harness.post_json(
                "/api/slash-commands",
                {
                    "name": "CodeReview",
                    "description": "Review code",
                    "prompt": "$ARGUMENTS",
                    "targets": [],
                },
                expected_status=400,
            )

            self.assertIn("lowercase", payload["error"])

    def test_review_import_adopts_existing_target_file(self) -> None:
        with AppTestHarness() as harness:
            target = harness.spec.home / ".codex" / "prompts" / "code-review.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                "---\ndescription: Review code\n---\n\nReview:\n$ARGUMENTS\n",
                encoding="utf-8",
            )

            payload = harness.get_json("/api/slash-commands")
            self.assertEqual(len(payload["reviewCommands"]), 1)
            self.assertEqual(payload["reviewCommands"][0]["kind"], "unmanaged")
            self.assertEqual(payload["reviewCommands"][0]["actions"], ["import"])

            imported = harness.post_json(
                "/api/slash-commands/review/import",
                {"target": "codex", "name": "code-review"},
            )

            self.assertTrue(imported["ok"])
            updated = harness.get_json("/api/slash-commands")
            self.assertEqual([command["name"] for command in updated["commands"]], ["code-review"])
            self.assertEqual(updated["reviewCommands"], [])

    def test_auto_adopt_imports_equivalent_unmanaged_command(self) -> None:
        with AppTestHarness() as harness:
            target = harness.spec.home / ".codex" / "prompts" / "auto-review.md"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                "---\ndescription: Auto review\n---\n\nReview automatically.\n",
                encoding="utf-8",
            )
            harness.put_json("/api/settings/auto-adopt/slash_commands", {"enabled": True})

            payload = harness.get_json("/api/slash-commands")
            self.assertEqual([command["name"] for command in payload["commands"]], ["auto-review"])
            self.assertEqual(payload["reviewCommands"], [])

    def test_drifted_target_can_be_restored_from_review(self) -> None:
        with AppTestHarness() as harness:
            harness.post_json(
                "/api/slash-commands",
                {
                    "name": "code-review",
                    "description": "Review code",
                    "prompt": "$ARGUMENTS",
                    "targets": ["codex"],
                },
            )
            target = harness.spec.home / ".codex" / "prompts" / "code-review.md"
            target.write_text("manual edit", encoding="utf-8")

            payload = harness.get_json("/api/slash-commands")
            self.assertEqual(payload["reviewCommands"][0]["kind"], "drifted")

            resolved = harness.post_json(
                "/api/slash-commands/review/resolve",
                {"target": "codex", "name": "code-review", "action": "restore_managed"},
            )

            self.assertTrue(resolved["ok"])
            self.assertIn("$ARGUMENTS", target.read_text(encoding="utf-8"))

    def test_missing_target_can_be_unbound(self) -> None:
        with AppTestHarness() as harness:
            harness.post_json(
                "/api/slash-commands",
                {
                    "name": "code-review",
                    "description": "Review code",
                    "prompt": "$ARGUMENTS",
                    "targets": ["codex"],
                },
            )
            target = harness.spec.home / ".codex" / "prompts" / "code-review.md"
            target.unlink()

            payload = harness.get_json("/api/slash-commands")
            self.assertEqual(payload["reviewCommands"][0]["kind"], "missing")

            resolved = harness.post_json(
                "/api/slash-commands/review/resolve",
                {"target": "codex", "name": "code-review", "action": "remove_binding"},
            )

            self.assertTrue(resolved["ok"])
            updated = harness.get_json("/api/slash-commands")
            self.assertEqual(updated["reviewCommands"], [])

    def test_opencode_and_cursor_render_using_declared_profiles(self) -> None:
        with AppTestHarness() as harness:
            response = harness.post_json(
                "/api/slash-commands",
                {
                    "name": "code-review",
                    "description": "Review code",
                    "prompt": "Review:\n$ARGUMENTS",
                    "targets": ["opencode", "cursor"],
                },
            )

            opencode_path = harness.spec.xdg_config_home / "opencode" / "commands" / "code-review.md"
            cursor_path = harness.spec.home / ".cursor" / "commands" / "code-review.md"
            opencode = opencode_path.read_text(encoding="utf-8")
            cursor = cursor_path.read_text(encoding="utf-8")

            self.assertTrue(response["ok"])
            self.assertTrue(opencode.startswith("---\ndescription:"))
            self.assertIn("Review:\n$ARGUMENTS", opencode)
            self.assertFalse(cursor.startswith("---"))
            self.assertTrue(cursor.startswith("Review code\n\nReview:\n$ARGUMENTS"))

    def test_one_sided_drift_is_auto_adopted_when_enabled(self) -> None:
        with AppTestHarness() as harness:
            harness.post_json(
                "/api/slash-commands",
                {
                    "name": "code-review",
                    "description": "Review code",
                    "prompt": "$ARGUMENTS",
                    "targets": ["codex"],
                },
            )
            target = harness.spec.home / ".codex" / "prompts" / "code-review.md"
            target.write_text("---\ndescription: Edited\n---\n\nEdited prompt\n", encoding="utf-8")

            harness.put_json("/api/settings/auto-adopt/slash_commands", {"enabled": True})

            payload = harness.get_json("/api/slash-commands")
            self.assertEqual(payload["reviewCommands"], [])
            command = next(c for c in payload["commands"] if c["name"] == "code-review")
            self.assertEqual(command["description"], "Edited")
            self.assertEqual(command["prompt"], "Edited prompt")
            drifted_entry = next(entry for entry in command["syncTargets"] if entry["target"] == "codex")
            self.assertEqual(drifted_entry["status"], "synced")

    def test_drifted_target_can_be_unbound_without_deleting_file(self) -> None:
        with AppTestHarness() as harness:
            harness.post_json(
                "/api/slash-commands",
                {
                    "name": "code-review",
                    "description": "Review code",
                    "prompt": "$ARGUMENTS",
                    "targets": ["codex"],
                },
            )
            target = harness.spec.home / ".codex" / "prompts" / "code-review.md"
            target.write_text("manual edit", encoding="utf-8")

            payload = harness.get_json("/api/slash-commands")
            self.assertEqual(payload["reviewCommands"][0]["actions"], ["restore_managed", "adopt_target", "remove_binding"])

            resolved = harness.post_json(
                "/api/slash-commands/review/resolve",
                {"target": "codex", "name": "code-review", "action": "remove_binding"},
            )

            self.assertTrue(resolved["ok"])
            self.assertTrue(target.exists())
            updated = harness.get_json("/api/slash-commands")
            unmanaged = next(row for row in updated["reviewCommands"] if row["target"] == "codex")
            self.assertEqual(unmanaged["kind"], "unmanaged")
            self.assertEqual(unmanaged["actions"], ["adopt_target"])

    def test_agy_slash_command_sync_and_auto_adopt(self) -> None:
        with AppTestHarness() as harness:
            # Create a slash command targeting agy
            harness.post_json(
                "/api/slash-commands",
                {
                    "name": "lint-check",
                    "description": "Run lint checks",
                    "prompt": "Run linting on $ARGUMENTS",
                    "targets": ["agy"],
                },
            )
            agy_cmd_path = harness.spec.home / ".gemini" / "antigravity-cli" / "commands" / "lint-check.md"
            self.assertTrue(agy_cmd_path.is_file())
            content = agy_cmd_path.read_text(encoding="utf-8")
            self.assertIn("description: \"Run lint checks\"", content)
            self.assertIn("Run linting on $ARGUMENTS", content)

            payload = harness.get_json("/api/slash-commands")
            cmd = next(c for c in payload["commands"] if c["name"] == "lint-check")
            agy_target = next(t for t in cmd["syncTargets"] if t["target"] == "agy")
            self.assertEqual(agy_target["status"], "synced")

    def test_inventory_excludes_disabled_and_undetected_harnesses(self) -> None:
        with AppTestHarness(omit_clis=("opencode", "hermes")) as harness:
            # 1. Undetected harnesses (droid, opencode, hermes) excluded from targets
            payload = harness.get_json("/api/slash-commands")
            target_ids = [t["id"] for t in payload["targets"]]
            self.assertIn("claude", target_ids)
            self.assertIn("codex", target_ids)
            self.assertNotIn("droid", target_ids)
            self.assertNotIn("opencode", target_ids)
            self.assertNotIn("hermes", target_ids)

            # 2. Disabling claude in settings drops it from targets
            harness.put_json("/api/settings/harnesses/claude/support", {"enabled": False})

            payload_disabled = harness.get_json("/api/slash-commands")
            target_ids_disabled = [t["id"] for t in payload_disabled["targets"]]
            self.assertNotIn("claude", target_ids_disabled)
            self.assertIn("codex", target_ids_disabled)

            # 3. Created command syncTargets agree with filtered targets
            harness.post_json(
                "/api/slash-commands",
                {
                    "name": "audit",
                    "description": "Audit",
                    "prompt": "Audit this",
                },
            )
            payload_with_cmd = harness.get_json("/api/slash-commands")
            cmd = payload_with_cmd["commands"][0]
            sync_target_ids = [st["target"] for st in cmd["syncTargets"]]
            self.assertNotIn("claude", sync_target_ids)
            self.assertNotIn("opencode", sync_target_ids)
            self.assertIn("codex", sync_target_ids)

            # 4. get_command agrees with filtered targets
            single_cmd = harness.get_json("/api/slash-commands/audit")
            single_sync_targets = [st["target"] for st in single_cmd["syncTargets"]]
            self.assertNotIn("claude", single_sync_targets)
            self.assertNotIn("opencode", single_sync_targets)
            self.assertIn("codex", single_sync_targets)


class SlashCommandUnmanageTests(unittest.TestCase):
    def test_unmanage_happy_path_materializes_local_files_and_reclassifies(self) -> None:
        with AppTestHarness() as harness:
            harness.post_json(
                "/api/slash-commands",
                {
                    "name": "code-review",
                    "description": "Review code",
                    "prompt": "Review: $ARGUMENTS",
                    "targets": ["codex"],
                },
            )
            codex_file = harness.spec.home / ".codex" / "prompts" / "code-review.md"
            self.assertTrue(codex_file.is_file())
            content_before = codex_file.read_text(encoding="utf-8")

            res = harness.post_json("/api/slash-commands/code-review/unmanage")
            self.assertTrue(res["ok"])

            # Store file is dropped
            store_file = harness.spec.xdg_data_home / "harness-asset-manager" / "slash-commands" / "commands" / "code-review.md"
            self.assertFalse(store_file.exists())

            # Harness copy survives and is byte-identical
            self.assertTrue(codex_file.is_file())
            self.assertEqual(codex_file.read_text(encoding="utf-8"), content_before)

            # Next inventory read reclassifies it as unmanaged reviewCommand
            payload = harness.get_json("/api/slash-commands")
            self.assertFalse(any(c["name"] == "code-review" for c in payload["commands"]))
            unmanaged = [r for r in payload["reviewCommands"] if r["name"] == "code-review"]
            self.assertEqual(len(unmanaged), 1)
            self.assertEqual(unmanaged[0]["kind"], "unmanaged")

    def test_unmanage_refuses_disabled_harness_with_binding(self) -> None:
        with AppTestHarness() as harness:
            harness.post_json(
                "/api/slash-commands",
                {
                    "name": "code-review",
                    "description": "Review code",
                    "prompt": "Review: $ARGUMENTS",
                    "targets": ["codex", "claude"],
                },
            )
            harness.put_json("/api/settings/harnesses/claude/support", {"enabled": False})

            res = harness.post_json("/api/slash-commands/code-review/unmanage", expected_status=409)
            self.assertIn("disabled harnesses still have bindings", res["error"])

    def test_unmanage_refuses_when_no_harness_bound(self) -> None:
        with AppTestHarness() as harness:
            # Create command with empty targets list
            harness.post_json(
                "/api/slash-commands",
                {
                    "name": "code-review",
                    "description": "Review code",
                    "prompt": "Review: $ARGUMENTS",
                    "targets": [],
                },
            )
            res = harness.post_json("/api/slash-commands/code-review/unmanage", expected_status=400)
            self.assertIn("turn on at least one harness", res["error"])

    def test_unmanage_nonexistent_command_returns_404(self) -> None:
        with AppTestHarness() as harness:
            harness.post_json("/api/slash-commands/missing/unmanage", expected_status=404)


if __name__ == "__main__":
    unittest.main()
