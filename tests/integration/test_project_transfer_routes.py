from __future__ import annotations

import asyncio
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from harness_asset_manager.api.app import create_app
from harness_asset_manager.application.agents.reconcile import AgentReconcileService
from harness_asset_manager.application.projects import filesystem
from harness_asset_manager.application.projects.discovery import _ScanBudget
from harness_asset_manager.application.projects.lockfile import (
    LOCKFILE_NAME,
    decode_lockfile,
)
from harness_asset_manager.application.skills.auto_adopt import SkillsAutoAdoptService
from harness_asset_manager.application.slash_commands.auto_adopt import (
    SlashCommandsAutoAdoptService,
)
from harness_asset_manager.application.slash_commands.models import SlashCommand
from tests.integration.test_api_token import asgi_request
from tests.support.app_harness import AppTestHarness
from tests.unit.test_project_registry import file_snapshot, git

_AGENT = b"---\nname: Demo\ndescription: Demo agent\n---\nfixture-private-body\n"
_SKILL = b"---\nname: demo\ndescription: Demo skill\n---\nfixture-private-skill\n"


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires native guarded publication")
class ProjectTransferRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.harness = self.enterContext(AppTestHarness())
        self.app = create_app(self.harness.container, enable_project_transfers=True, allow_remote=True,
                              api_token="fixture-token")
        self.root_a, self.project_a = await self.checkout("a")
        self.root_b, self.project_b = await self.checkout("b")
        self.user_agent = self.harness.container.agents_store.path_for("demo")
        self.user_agent.write_bytes(_AGENT)
        self.user = self.locator()
        self.asset = self.locator(self.project_a)

    @staticmethod
    def locator(project: str | None = None, *, family: str = "agents", slug: str = "demo") -> dict:
        return {
            "scope": {"kind": "project", "projectId": project} if project else {"kind": "user"},
            "harness": "claude", "family": family, "slug": slug,
        }

    async def checkout(self, name: str, *, app=None, root: Path | None = None) -> tuple[Path, str]:
        if root is None:
            root = self.harness.spec.home / name
            root.mkdir()
            git(root, "init", "-q")
        body = {"root": str(root), "name": name, "enabledHarnesses": ["claude"]}
        record = await self.request("", body, project="", status=201, app=app)
        return root, record["id"]

    async def request(self, action: str, body=None, *, project=None, status=200, app=None,
                      headers=None, client=("127.0.0.1", 54321), method="POST") -> dict:
        project = self.project_a if project is None else project
        path = "/api/projects" + (f"/{project}/{action}" if project else "")
        actual, _, raw = await asgi_request(
            app or self.app, method, path,
            headers={"Host": "localhost", "Content-Type": "application/json", **(headers or {})},
            body=json.dumps(body) if body is not None else None, client=client,
        )
        self.assertEqual(actual, status, raw)
        return json.loads(raw)

    async def install_request(self, *, destination=None, source=None, project=None, source_project=None) -> dict:
        source = source or self.user
        selected = await self.request("capture", {"source": source}, project=source_project or project)
        return {
            "operation": "install", "source": source, "destination": destination or self.asset,
            "revision": selected["revision"], "selectionToken": selected["selectionToken"],
        }

    async def apply(self, preview: dict, *, project=None, status=200, **options) -> dict:
        return await self.request("apply", {"token": preview["token"], **options}, project=project, status=status)

    async def test_gate_and_all_routes_remain_local(self) -> None:
        default = create_app(self.harness.container)
        headers = {"Host": "localhost"}
        self.assertEqual(
            await asgi_request(self.app, "GET", "/api/settings", headers=headers),
            await asgi_request(default, "GET", "/api/settings", headers=headers),
        )
        source = {"source": self.user}
        for action, request in (
            ("capture", source), ("preview", {"destination": self.asset}), ("apply", {"token": str(uuid4())}),
            ("check-updates", {"target": self.asset}), ("reconnect-source", {"target": self.asset}),
        ):
            with self.subTest(action=action):
                await self.request(action, request, app=default, status=404)
                error = await self.request(action, request, status=403, client=("192.0.2.1", 80),
                                           headers={"Authorization": "Bearer fixture-token"})
                self.assertEqual(error["code"], "forbidden")
                error = await self.request(action, request, status=403, headers={"X-Forwarded-For": "192.0.2.1"})
                self.assertEqual(error["code"], "forbidden")
        response = await self.request("preview", {
            "operation": "import_to_user", "source": self.asset, "destination": self.user,
        }, status=422)
        self.assertEqual(response["code"], "validation_error")

    async def test_asset_change_switch_gates_writes_and_discards_in_progress_reviews(self) -> None:
        app = create_app(self.harness.container, enable_project_preference_copies=True)
        create = {"content": _AGENT.decode(), "expectedDigest": None, "expectedLocationRevision": 0}
        edit = "edit/claude/agents/manual"

        async def toggle(enabled, *, status=200, headers=None):
            return await self.request("asset-changes", {"enabled": enabled}, app=app, project="write-settings",
                                      method="PUT", status=status, headers=headers)

        await self.request(edit, create, app=app, method="PUT", status=404)
        await toggle(True, status=403, headers={"Origin": "https://outside.example.invalid"})
        await toggle("true", status=422)
        active = await toggle(True)
        self.assertEqual(active["transfers"], {"configured": True, "available": True, "reason": "available"})
        self.assertTrue(active["preferenceCopies"]["available"])
        self.assertFalse(active["userImports"]["available"])
        self.assertFalse((self.root_a / ".claude/agents").exists())

        self.app, original = app, self.app
        try:
            captured = await self.install_request()
            preview = await self.request("preview", captured)
            await toggle(False)
            await self.apply(preview, status=404)
            await self.request(edit, create, method="PUT", status=404)
            await toggle(True)
            await self.apply(preview, status=409)
            await self.request("preview", captured, status=409)
            self.assertFalse((self.root_a / ".claude/agents/demo.md").exists())

            # Direct edits and installs remain individually explicit after re-enabling.
            await self.request(edit, create, method="PUT")
            fresh = await self.request("preview", await self.install_request())
            await self.apply(fresh)
            self.assertTrue((self.root_a / ".claude/agents/demo.md").is_file())
            self.assertTrue((self.root_a / ".claude/agents/manual.md").is_file())
            disabled = await toggle(False)
            self.assertEqual(disabled["transfers"], {"configured": False, "available": False, "reason": "disabled"})
            await self.request(edit, method="GET")
        finally:
            self.app = original

    async def test_store_switch_invalidates_prior_previews_and_uses_the_new_store(self) -> None:
        preview = await self.request("preview", await self.install_request())
        new_store = self.harness.spec.home / "new-store"
        status, _, raw = await asgi_request(
            self.app, "PUT", "/api/settings/store",
            headers={"Host": "localhost", "Content-Type": "application/json"},
            body=json.dumps({"mode": "use", "path": str(new_store), "create": True}),
        )
        self.assertEqual(status, 200, raw)
        error = await self.apply(preview, status=409)
        self.assertEqual(error["code"], "stale_preview")
        self.assertFalse((self.root_a / LOCKFILE_NAME).exists())

        new_agent = self.app.state.container.agents_store.path_for("demo")
        self.assertTrue(new_agent.is_relative_to(new_store))
        current_bytes = _AGENT + b"new store\n"
        new_agent.write_bytes(current_bytes)
        current_preview = await self.request("preview", await self.install_request())
        await self.apply(current_preview)
        self.assertEqual((self.root_a / ".claude/agents/demo.md").read_bytes(), current_bytes)
        self.assertEqual(self.user_agent.read_bytes(), _AGENT)

    async def test_store_move_preserves_the_snapshot_used_for_project_resync(self) -> None:
        preview = await self.request("preview", await self.install_request())
        await self.apply(preview)
        installed = self.root_a / ".claude/agents/demo.md"
        installed.write_bytes(_AGENT + b"local edit\n")
        status, _, raw = await asgi_request(
            self.app, "PUT", "/api/settings/store",
            headers={"Host": "localhost", "Content-Type": "application/json"},
            body=json.dumps({"mode": "move", "path": str(self.harness.spec.home / "moved-store")}),
        )
        self.assertEqual(status, 200, raw)
        resync = await self.request("preview", {"operation": "resync", "destination": self.asset})
        await self.apply(resync, confirmReplacement=True)
        self.assertEqual(installed.read_bytes(), _AGENT)

    async def test_canonical_command_rendering_and_no_skill_adoption(self) -> None:
        local_skill = self.harness.spec.claude_root / "demo"
        local_skill.mkdir()
        (local_skill / "SKILL.md").write_bytes(_SKILL)
        before = file_snapshot(self.harness.spec.claude_root)
        absent = await self.request("capture", {"source": self.locator(family="skills")}, status=409)
        self.assertEqual(absent["code"], "source_unavailable")
        self.assertFalse((self.harness.spec.skills_store_root / "demo").exists())
        self.assertEqual(file_snapshot(self.harness.spec.claude_root), before)

        commands = self.harness.container.slash_command_store
        commands.create_command(SlashCommand("demo", "Demo command", "fixture-private-prompt"))
        canonical = commands.command_path("demo").read_bytes()
        source = self.locator(family="slash_commands")
        target = self.locator(self.project_a, family="slash_commands")
        intent = await self.install_request(source=source, destination=target)
        preview = await self.request("preview", intent)
        self.assertEqual(preview["rendererVersion"], "claude-command-markdown-v1")
        self.assertNotEqual(preview["pin"]["revision"], preview["pin"]["installedDigest"])
        self.assertNotIn("fixture-private-prompt", json.dumps(preview))
        await self.apply(preview)
        self.assertIn(b"fixture-private-prompt", (self.root_a / preview["destinationPath"]).read_bytes())
        self.assertEqual(commands.command_path("demo").read_bytes(), canonical)
        self.assertFalse((self.harness.spec.home / ".claude/commands/demo.md").exists())

    async def test_user_source_list_is_local_bounded_and_skips_reconciliation(self) -> None:
        live_only = self.harness.spec.claude_root / "live-only"
        live_only.mkdir()
        (live_only / "SKILL.md").write_bytes(_SKILL)
        canonical = self.harness.spec.skills_store_root / "doc"
        canonical.mkdir()
        (canonical / "SKILL.md").write_bytes(_SKILL)
        malformed = self.harness.spec.skills_store_root / "malformed"
        malformed.mkdir()
        (malformed / "SKILL.md").write_bytes(b"\x00")
        (self.harness.spec.skills_store_root / "linked").symlink_to(live_only, target_is_directory=True)
        commands = self.harness.container.slash_command_store
        commands.create_command(SlashCommand("demo", "Demo command", "fixture-private-prompt"))
        commands.command_path("broken").write_text("broken TOML")
        path = "user-sources/claude/skills"
        before = file_snapshot(self.harness.spec.home)
        with (
            patch.object(SkillsAutoAdoptService, "reconcile", side_effect=AssertionError("skill reconcile")),
            patch.object(AgentReconcileService, "reconcile", side_effect=AssertionError("agent reconcile")),
            patch.object(SlashCommandsAutoAdoptService, "reconcile", side_effect=AssertionError("command reconcile")),
        ):
            self.assertEqual(await self.request(path, method="GET"), [self.locator(family="skills", slug="doc")])
            self.assertEqual(await self.request("user-sources/claude/agents", method="GET"), [self.user])
            self.assertEqual(await self.request("user-sources/claude/slash_commands", method="GET"), [
                self.locator(family="slash_commands"),
            ])
        self.assertEqual(file_snapshot(self.harness.spec.home), before)
        await self.request(path, method="GET", app=create_app(self.harness.container), status=404)
        await self.request(path, method="GET", status=403, client=("192.0.2.1", 80),
                           headers={"Authorization": "Bearer fixture-token"})
        await self.request(path, method="GET", project=str(uuid4()), status=404)
        with patch("harness_asset_manager.application.projects.transfers._ScanBudget",
                   return_value=_ScanBudget(remaining_entries=1)):
            await self.request(path, method="GET", status=422)
        self.assertEqual(file_snapshot(self.harness.spec.home), before)

    async def test_capture_revalidates_listed_source_and_explicit_review_rejects_drift(self) -> None:
        path = "user-sources/claude/agents"
        source, = await self.request(path, method="GET")
        self.user_agent.write_bytes(b"\0")
        await self.request("capture", {"source": source}, status=422)
        self.user_agent.write_bytes(_AGENT)
        intent = await self.install_request(source=source)
        self.user_agent.write_bytes(_AGENT + b"changed after capture\n")
        self.assertEqual((await self.request("preview", intent, status=409))["code"], "stale_preview")
        preview = await self.request("preview", await self.install_request())
        self.user_agent.unlink()
        self.assertEqual((await self.apply(preview, status=409))["code"], "stale_preview")
        self.assertFalse((self.root_a / LOCKFILE_NAME).exists())
        self.assertFalse((self.root_a / preview["destinationPath"]).exists())

    async def test_captured_user_locator_binds_its_harness(self) -> None:
        source_dir = self.harness.spec.skills_store_root / "demo"
        source_dir.mkdir()
        (source_dir / "SKILL.md").write_bytes(_SKILL)
        self.harness.container.projects.update(UUID(self.project_a), None, ("claude", "codex"))
        source, = await self.request("user-sources/codex/skills", method="GET")
        self.assertEqual(source, {**self.locator(family="skills"), "harness": "codex"})
        target = {**self.locator(self.project_a, family="skills"), "harness": "codex"}
        intent = await self.install_request(source=source, destination=target)
        mutated = {**intent, "source": {**source, "harness": "claude"}}
        self.assertEqual((await self.request("preview", mutated, status=409))["code"], "stale_preview")
        preview = await self.request("preview", intent)
        self.assertEqual(preview["destination"], target)
        self.assertEqual(preview["destinationPath"], ".agents/skills/demo")

    async def test_occupied_skill_diff_uses_metadata_for_binary_large_and_config_files(self) -> None:
        source = self.harness.spec.skills_store_root / "demo"
        live = self.root_a / ".claude/skills/demo"
        source.mkdir()
        live.mkdir(parents=True)
        files = {
            "SKILL.md": (_SKILL + b"new instruction\n", _SKILL + b"old instruction\n"),
            "asset.txt": (b"\x00new-binary", b"\x00old-binary"),
            "large.txt": (b"large-new" * 4000, b"large-old" * 4000),
            "settings.json": (b'{"value":"config-new"}', b'{"value":"config-old"}'),
        }
        for name, (new, old) in files.items():
            (source / name).write_bytes(new)
            (live / name).write_bytes(old)
        (source / "asset.txt").chmod(0o755)
        intent = await self.install_request(
            source=self.locator(family="skills"), destination=self.locator(self.project_a, family="skills"),
        )
        collision = await self.request("preview", intent, status=409)
        self.assertEqual(collision["code"], "collision")
        self.assertEqual(collision["destination"], intent["destination"])
        self.assertEqual(collision["destinationPath"], ".claude/skills/demo")
        self.assertNotIn("token", collision)
        self.assertIn("-old instruction\n+new instruction", collision["diff"])
        self.assertIn("+ 100755 sha256:", collision["diff"])
        self.assertNotRegex(collision["diff"], r"(?:config|binary|large)-(?:new|old)")
        self.assertLess(len(collision["diff"]), 4096)
        self.assertEqual(len(collision["fileChanges"]), len(files))
        self.assertEqual((live / "SKILL.md").read_bytes(), files["SKILL.md"][1])
        self.assertFalse((self.root_a / LOCKFILE_NAME).exists())

    async def test_install_scope_binding_git_change_replay_and_audit(self) -> None:
        intent = await self.install_request()
        before = file_snapshot(self.harness.spec.agents_root)
        backup = self.root_b / ".claude/agents/demo.md"
        await self.request("preview", intent, project=self.project_b, status=422)
        wrong_source = await self.request("preview", {**intent, "source": self.locator(slug="other")}, status=409)
        self.assertEqual(wrong_source["code"], "stale_preview")
        preview = await self.request("preview", intent)
        live = self.root_a / preview["destinationPath"]
        self.assertEqual(preview["effect"], "create")
        self.assertNotIn("fixture-private-body", json.dumps(preview))
        self.assertIsNone(preview["fileChanges"][0]["before"])
        self.assertFalse(preview["fileChanges"][0]["after"]["executable"])
        self.assertIsNotNone(datetime.fromisoformat(preview["expiresAt"]).tzinfo)
        self.assertFalse(live.exists())
        self.assertEqual((await self.apply(preview, project=self.project_b, status=409))["code"], "stale_preview")
        git(self.root_a, "symbolic-ref", "HEAD", "refs/heads/switched")
        self.assertEqual((await self.apply(preview, status=409))["code"], "stale_preview")
        self.assertFalse(live.exists())
        self.assertFalse((self.root_a / LOCKFILE_NAME).exists())
        preview = await self.request("preview", intent)
        self.assertEqual((await self.apply(preview, project=self.project_b, status=409))["code"], "stale_preview")
        result = await self.apply(preview)
        self.assertEqual(result["affected"], [{
            "locator": self.asset, "resultingDigest": preview["pin"]["installedDigest"],
        }])
        self.assertEqual(live.read_bytes(), _AGENT)
        self.assertFalse(backup.exists())
        self.assertFalse((self.root_a / ".git/index").exists())
        self.assertEqual(file_snapshot(self.harness.spec.agents_root), before)
        self.assertEqual((await self.apply(preview, status=409))["code"], "stale_preview")
        noop = await self.request("preview", intent)
        self.assertEqual(noop["effect"], "no_change")
        self.assertEqual(await self.apply(noop), {"affected": []})

        audit = self.harness.container.paths.mutation_audit_path.read_text()
        for private in ("fixture-private-body", str(self.root_a), str(self.user_agent), preview["token"]):
            self.assertNotIn(private, audit)

    async def test_collision_link_drift_update_and_resync_require_confirmation(self) -> None:
        intent = await self.install_request()
        live = self.root_a / ".claude/agents/demo.md"
        live.parent.mkdir(parents=True)
        live.write_bytes(_AGENT + b"unmanaged content")
        conflict = await self.request("preview", {**intent, "linkExisting": True}, status=409)
        self.assertEqual(conflict["code"], "collision")
        self.assertNotIn("token", conflict)
        self.assertIn("-unmanaged content", conflict["diff"])
        self.assertFalse((self.root_a / LOCKFILE_NAME).exists())
        live.write_bytes(_AGENT)
        before = live.stat().st_ino
        self.assertEqual((await self.request("preview", intent, status=409))["code"], "collision")
        linked = await self.request("preview", {**intent, "linkExisting": True})
        self.assertEqual((linked["effect"], linked["fileChanges"]), ("link", []))
        await self.apply(linked)
        self.assertEqual(live.stat().st_ino, before)
        self.assertEqual((await self.request("check-updates", {"target": self.asset}))["sourceStatus"], "current")

        live.write_bytes(_AGENT + b"local edit\n")
        self.user_agent.write_bytes(_AGENT + b"source edit\n")
        checked = await self.request("check-updates", {"target": self.asset})
        self.assertEqual((checked["localStatus"], checked["sourceStatus"]), ("modified", "update_available"))
        update = {
            "operation": "update", "destination": self.asset, "revision": checked["availableRevision"],
            "selectionToken": checked["selectionToken"],
        }
        preview = await self.request("preview", update)
        self.assertEqual(preview["effect"], "replace")
        self.assertEqual(preview["fileChanges"][0]["before"], preview["localChanges"][0]["after"])
        self.assertEqual((await self.apply(preview, status=409))["code"], "replacement_confirmation_required")
        await self.apply(preview, confirmReplacement="true", status=422)
        self.assertTrue(live.read_bytes().endswith(b"local edit\n"))
        await self.apply(preview, confirmReplacement=True)
        self.assertTrue(live.read_bytes().endswith(b"source edit\n"))
        live.write_bytes(_AGENT)
        resync = await self.request("preview", {"operation": "resync", "destination": self.asset})
        self.assertEqual(resync["effect"], "replace")
        self.assertEqual(resync["pin"], preview["pin"])
        self.assertEqual((await self.apply(resync, status=409))["code"], "replacement_confirmation_required")
        await self.apply(resync, confirmReplacement=True)
        self.assertTrue(live.read_bytes().endswith(b"source edit\n"))
        live.unlink()
        resync = await self.request("preview", {"operation": "resync", "destination": self.asset})
        self.assertEqual(resync["effect"], "create")
        await self.apply(resync)
        self.assertTrue(live.read_bytes().endswith(b"source edit\n"))
        self.user_agent.unlink()
        unavailable = await self.request("check-updates", {"target": self.asset})
        self.assertEqual((unavailable["localStatus"], unavailable["sourceStatus"]), ("pinned", "unavailable"))

    async def test_selection_and_apply_expiry_and_simultaneous_replay(self) -> None:
        with patch("harness_asset_manager.application.projects.transfers.TRANSFER_TOKEN_TTL_SECONDS", 0):
            expired = await self.install_request()
        self.assertEqual((await self.request("preview", expired, status=409))["code"], "stale_preview")
        intent = await self.install_request()
        with patch("harness_asset_manager.application.projects.transfers.TRANSFER_TOKEN_TTL_SECONDS", 0):
            expired_preview = await self.request("preview", intent)
        self.assertEqual((await self.apply(expired_preview, status=409))["code"], "stale_preview")
        preview = await self.request("preview", intent)
        args = {
            "headers": {"Host": "localhost", "Content-Type": "application/json"},
            "body": json.dumps({"token": preview["token"]}),
        }
        path = f"/api/projects/{self.project_a}/apply"
        responses = await asyncio.gather(*(asgi_request(self.app, "POST", path, **args) for _ in range(2)))
        self.assertEqual(sorted(response[0] for response in responses), [200, 409])
        failure = next(response for response in responses if response[0] == 409)
        self.assertEqual(json.loads(failure[2])["code"], "stale_preview")

    async def test_invalid_lock_origin_state_and_interrupted_publication(self) -> None:
        intent = await self.install_request()
        lock = self.root_a / LOCKFILE_NAME
        lock.write_text('{"schemaVersion":99,"fixture":"fixture-private-lock"}')
        error = await self.request("preview", intent, status=409)
        self.assertEqual(error["code"], "invalid_lockfile")
        self.assertNotIn("fixture-private-lock", json.dumps(error))
        lock.unlink()
        preview = await self.request("preview", intent)

        native = filesystem._NativeRename.__call__
        def interrupt(rename, src_fd, source, dst_fd, destination, *, exchange):
            if destination == LOCKFILE_NAME:
                raise OSError("fixture-private-interruption")
            return native(rename, src_fd, source, dst_fd, destination, exchange=exchange)

        with patch.object(filesystem._NativeRename, "__call__", interrupt):
            error = await self.apply(preview, status=409)
        self.assertEqual(error["code"], "recovery_required")
        self.assertNotIn("fixture-private-interruption", json.dumps(error))
        self.assertFalse(lock.exists())
        self.assertEqual((self.root_a / preview["destinationPath"]).read_bytes(), _AGENT)

        restarted = create_app(self.harness.container, enable_project_transfers=True)
        state = self.harness.container.paths.state_dir
        snapshots = [file_snapshot(path) for path in (self.root_a, self.root_b, state)]
        inventory = await self.request("inventory/claude/agents", app=restarted, method="GET")
        self.assertTrue(inventory["recoveryRequired"])
        inventory_b = await self.request("inventory/claude/agents", app=restarted, project=self.project_b, method="GET")
        self.assertFalse(inventory_b["recoveryRequired"])
        for action, request in (
            ("preview", intent), ("capture", {"source": self.asset}), ("check-updates", {"target": self.asset}),
        ):
            error = await self.request(action, request, app=restarted, status=409)
            self.assertEqual(error["code"], "recovery_required")
        self.assertEqual([file_snapshot(path) for path in (self.root_a, self.root_b, state)], snapshots)

        origin_store = state / "project-origins.json"
        origin_store.write_text('{"fixture":"fixture-private-state"}')
        error = await self.request("capture", {"source": self.user}, project=self.project_b, status=503)
        self.assertNotIn("fixture-private-state", json.dumps(error))

    async def test_native_git_clone_reconnect_and_project_to_project_capture(self) -> None:
        source = self.harness.container.skills_store.root / "demo"
        source.mkdir()
        (source / "SKILL.md").write_bytes(_SKILL)
        (source / "resource.bin").write_bytes(b"\0\xff")
        (source / "run.sh").write_bytes(b"#!/bin/sh\nexit 0\n")
        (source / "run.sh").chmod(0o755)
        user = self.locator(family="skills")
        asset = self.locator(self.project_a, family="skills")
        intent = await self.install_request(source=user, destination=asset)
        preview = await self.request("preview", intent)
        self.assertIn("100755", preview["diff"])
        self.assertNotIn("fixture-private-skill", preview["diff"])
        await self.apply(preview)
        git(self.root_a, "add", "--", ".claude/skills/demo", LOCKFILE_NAME)
        git(self.root_a, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "Record portable project skill")

        fresh = self.enterContext(AppTestHarness())
        app = create_app(fresh.container, enable_project_transfers=True)
        clone = fresh.spec.home / "clone"
        git(self.root_a, "clone", "-q", str(self.root_a), str(clone))
        _, clone_id = await self.checkout("clone", app=app, root=clone)
        locator = self.locator(clone_id, family="skills")
        clone_inventory = await self.request("inventory/claude/skills", project=clone_id, app=app, method="GET")
        [cloned_asset] = clone_inventory["items"]
        self.assertIs(cloned_asset["sourceMapped"], False)
        self.assertEqual((clone / ".claude/skills/demo/resource.bin").read_bytes(), b"\0\xff")
        self.assertTrue((clone / ".claude/skills/demo/run.sh").stat().st_mode & 0o111)
        pin, = decode_lockfile((clone / LOCKFILE_NAME).read_bytes())
        self.assertEqual(str(pin.source_id), preview["pin"]["sourceId"])
        checked = await self.request("check-updates", {"target": locator}, project=clone_id, app=app)
        self.assertEqual((checked["localStatus"], checked["sourceStatus"]), ("pinned", "unmapped"))

        origin_root = fresh.spec.home / "origin"
        origin_root.mkdir()
        git(origin_root, "init", "-q")
        origin_skill = origin_root / ".claude/skills/demo"
        origin_skill.mkdir(parents=True)
        for file in source.iterdir():
            copy = origin_skill / file.name
            copy.write_bytes(file.read_bytes())
            copy.chmod(file.stat().st_mode & 0o777)
        _, origin_id = await self.checkout("origin", app=app, root=origin_root)
        origin = self.locator(origin_id, family="skills")
        reconnect = {"target": locator, "source": origin, "verifiedRevision": pin.revision}
        await self.request("reconnect-source", {**reconnect, "confirmed": 1}, project=clone_id, app=app, status=422)
        wrong = "sha256:" + "0" * 64
        await self.request("reconnect-source", {**reconnect, "confirmed": True, "verifiedRevision": wrong},
                           project=clone_id, app=app, status=409)
        reconnected = await self.request("reconnect-source", {**reconnect, "confirmed": True}, project=clone_id, app=app)
        mapped_inventory = await self.request("inventory/claude/skills", project=clone_id, app=app, method="GET")
        [mapped_asset] = mapped_inventory["items"]
        self.assertIs(mapped_asset["sourceMapped"], True)
        self.assertEqual(reconnected["pin"], preview["pin"])
        (origin_skill / "run.sh").chmod(0o644)
        checked = await self.request("check-updates", {"target": locator}, project=clone_id, app=app)
        self.assertEqual(checked["sourceStatus"], "update_available")
        update = await self.request("preview", {
            "operation": "update", "destination": locator, "revision": checked["availableRevision"],
            "selectionToken": checked["selectionToken"],
        }, project=clone_id, app=app)
        change, = update["fileChanges"]
        self.assertEqual(change["before"]["digest"], change["after"]["digest"])
        self.assertTrue(change["before"]["executable"])
        self.assertFalse(change["after"]["executable"])
        self.assertEqual(update["effect"], "replace")

        selected = await self.request("capture", {"source": locator}, project=clone_id, app=app)
        self.assertEqual(selected["sourceId"], preview["pin"]["sourceId"])
        target = self.locator(origin_id, family="skills", slug="copy")
        copied = await self.request("preview", {
            "operation": "install", "source": locator, "destination": target,
            "revision": selected["revision"], "selectionToken": selected["selectionToken"],
        }, project=origin_id, app=app)
        await self.request("apply", {"token": copied["token"]}, project=origin_id, app=app)
        self.assertEqual(copied["pin"], preview["pin"])
        self.assertEqual((origin_root / ".claude/skills/copy/resource.bin").read_bytes(), b"\0\xff")
