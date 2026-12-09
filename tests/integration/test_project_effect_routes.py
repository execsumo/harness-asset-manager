from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tomllib
import unittest
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import UUID, uuid4

from harness_asset_manager.api import project_effects
from harness_asset_manager.api.app import create_app
from harness_asset_manager.application import build_backend_container
from harness_asset_manager.application.projects import (
    filesystem,
    preferences,
    user_imports,
)
from harness_asset_manager.application.projects.registry import registry_path
from harness_asset_manager.application.projects.transfers import UserAsset
from harness_asset_manager.application.projects.write_settings import (
    ProjectWriteOptions,
    read_project_write_settings,
    update_project_write_settings,
)
from harness_asset_manager.application.skills.marketplace import MarketplaceCatalog
from harness_asset_manager.atomic_files import file_lock
from harness_asset_manager.errors import MutationError
from harness_asset_manager.runtime.state import (
    RuntimeLaunchOptions,
    RuntimeState,
    load_runtime_state,
    write_runtime_state,
)
from tests.integration.test_api_token import asgi_request
from tests.support.fake_home import create_fake_home_spec
from tests.unit.test_project_registry import file_snapshot, git

_AGENT = b"---\nname: Test\ndescription: Test agent\n---\nprivate-fixture-agent\n"
_SKILL = b"---\nname: test\ndescription: Test skill\n---\nprivate-fixture-skill\n"
_COMMAND = b"---\ndescription: Test command\n---\nprivate-fixture-command\n"
_SETTINGS = b'{\r\n "showTurnDuration" : true, "spinnerTipsEnabled": false, "env":{"PRIVATE":"fixture-value"}\r\n}\r\n'


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires native guarded publication")
class ProjectEffectRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = self.enterContext(TemporaryDirectory())
        self.spec = create_fake_home_spec(Path(directory).resolve())
        self.container = build_backend_container(
            self.spec.env(), marketplace_catalog=MarketplaceCatalog(warm_on_init=False),
        )
        self.app = self.make_app()
        self.root_a, self.project_a = await self.checkout("a")
        self.root_b, self.project_b = await self.checkout("b")
        paths = self.container.paths
        local = registry_path(paths.state_dir, paths.data_dir)
        assert local is not None
        self.local = local.parent
        self.user_settings = self.spec.home / ".claude/settings.json"

    def make_app(self, *, imports=True, preferences=True, transfers=False):
        return create_app(
            self.container, enable_project_user_imports=imports,
            enable_project_preference_copies=preferences, enable_project_transfers=transfers,
            allow_remote=True, api_token="fixture-token",
        )

    async def checkout(self, name: str) -> tuple[Path, str]:
        root = self.spec.home / name
        root.mkdir()
        git(root, "init", "-q")
        record = await self.request("", {
            "root": str(root), "name": name, "enabledHarnesses": ["claude", "codex"],
        }, project="", status=201)
        return root, record["id"]

    async def request(
        self, action: str, body=None, *, project=None, status=200, app=None, method="POST",
        headers=None, client=("127.0.0.1", 54321),
    ) -> dict:
        project = self.project_a if project is None else project
        path = "/api/projects" + (f"/{project}/{action}" if project else "")
        actual, _, raw = await asgi_request(
            app or self.app, method, path,
            headers={"Host": "localhost", "Content-Type": "application/json", **(headers or {})},
            body=json.dumps(body) if body is not None else None, client=client,
        )
        self.assertEqual(actual, status, raw)
        return json.loads(raw) if raw else {}

    @staticmethod
    def scope(project: str | None) -> dict:
        return {"kind": "project", "projectId": project} if project else {"kind": "user"}

    def asset(self, project: str | None, *, family="agents", harness="claude", slug="test") -> dict:
        return {"scope": self.scope(project), "harness": harness, "family": family, "slug": slug}

    def settings(self, project: str | None, keys=("showTurnDuration", "spinnerTipsEnabled")) -> dict:
        return {"scope": self.scope(project), "harness": "claude", "family": "configs", "keys": list(keys)}

    @staticmethod
    def put(path: Path, data: bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def import_body(self, *, project=None, family="agents", harness="claude", slug="test") -> dict:
        return {
            "operation": "import_to_user",
            "source": self.asset(project or self.project_a, family=family, harness=harness),
            "destination": self.asset(None, family=family, harness=harness, slug=slug),
        }

    def preference_body(self, source, destination, *, keys=("showTurnDuration", "spinnerTipsEnabled")) -> dict:
        return {
            "operation": "copy_preferences",
            "source": self.settings(source, keys),
            "destination": self.settings(destination, keys),
        }

    async def test_relink_invalidates_import_and_preference_reviews_even_after_move_back(self) -> None:
        self.put(self.root_a / ".claude/agents/test.md", _AGENT)
        self.put(self.root_a / ".claude/settings.json", _SETTINGS)
        self.put(self.user_settings, b'{"showTurnDuration":false}\n')
        calls = (
            ("import-to-user", self.import_body()),
            ("copy-preferences", self.preference_body(self.project_a, None, keys=("showTurnDuration",))),
            ("copy-preferences", self.preference_body(None, self.project_a, keys=("showTurnDuration",))),
        )
        reviewed = [await self.request(f"{action}/preview", body) for action, body in calls]
        moved = self.root_a.with_name("moved-checkout")
        self.root_a.rename(moved)
        moved_response = await self.request("relink", {"root": str(moved)})
        self.assertEqual((moved_response["id"], moved_response["locationRevision"]), (self.project_a, 1))
        moved.rename(self.root_a)
        back_response = await self.request("relink", {"root": str(self.root_a)})
        self.assertEqual(back_response["locationRevision"], 2)

        for (action, body), preview in zip(calls, reviewed, strict=True):
            with self.subTest(operation=action, source=body["source"]):
                refused = await self.request(f"{action}/apply", self.apply_body(body, preview), status=409)
                self.assertEqual(refused["code"], "stale_preview")
        self.assertFalse(self.container.agents_store.path_for("test").exists())
        self.assertEqual(self.user_settings.read_bytes(), b'{"showTurnDuration":false}\n')
        self.assertEqual((self.root_a / ".claude/settings.json").read_bytes(), _SETTINGS)
        for action, body in calls[:2]:
            fresh = await self.request(f"{action}/preview", body)
            await self.request(f"{action}/apply", self.apply_body(body, fresh))

    @staticmethod
    def apply_body(body: dict, reviewed: dict) -> dict:
        return {"token": reviewed["token"], "confirmed": True, "source": body["source"], "destination": body["destination"]}

    async def test_switching_user_store_invalidates_effects_and_scopes_import_receipts(self) -> None:
        self.put(self.root_a / ".claude/agents/test.md", _AGENT)
        self.put(self.root_a / ".claude/settings.json", _SETTINGS)
        self.put(self.user_settings, b'{"showTurnDuration":false}\n')
        body = self.import_body()
        reviewed = await self.request("import-to-user/preview", body)
        await self.request("import-to-user/apply", self.apply_body(body, reviewed))
        import_copy = self.import_body(slug="another")
        stale_import = await self.request("import-to-user/preview", import_copy)
        copy = self.preference_body(self.project_a, None, keys=("showTurnDuration",))
        stale_copy = await self.request("copy-preferences/preview", copy)

        new_store = self.spec.home / "new-store"
        status, _, raw = await asgi_request(
            self.app, "PUT", "/api/settings/store",
            headers={"Host": "localhost", "Content-Type": "application/json"},
            body=json.dumps({"mode": "use", "path": str(new_store), "create": True}),
        )
        self.assertEqual(status, 200, raw)
        for path, request, preview in (("import-to-user", import_copy, stale_import), ("copy-preferences", copy, stale_copy)):
            result = await self.request(f"{path}/apply", self.apply_body(request, preview), status=409)
            self.assertEqual(result["code"], "stale_preview")
        self.assertEqual(json.loads(self.user_settings.read_bytes()), {"showTurnDuration": False})
        after_switch = await self.request("import-to-user/preview", body)
        await self.request("import-to-user/apply", self.apply_body(body, after_switch))
        self.assertEqual((new_store / "agents/test.md").read_bytes(), _AGENT)
        self.assertEqual(self.container.agents_store.path_for("test").read_bytes(), _AGENT)

    async def test_independent_capabilities_schema_and_remote_boundary(self) -> None:
        default = create_app(self.container)
        for app, expected in ((default, (False, False, False)), (self.app, (False, True, True)),
                              (self.make_app(imports=False), (False, False, True)),
                              (self.make_app(preferences=False, transfers=True), (True, True, False))):
            listing = await self.request("", app=app, method="GET", project="")
            self.assertEqual(tuple(listing[key] for key in (
                "transferWritesAvailable", "userImportWritesAvailable", "preferenceCopyWritesAvailable",
            )), expected)

        for action in ("import-to-user/preview", "import-to-user/apply", "copy-preferences/preview", "copy-preferences/apply"):
            self.assertIn(f"/api/projects/{{project_id}}/{action}", self.app.openapi()["paths"])
            # Import routes are mounted but gated at request time; preference copies stay launch-gated.
            self.assertEqual(f"/api/projects/{{project_id}}/{action}" in default.openapi()["paths"],
                             action.startswith("import-to-user/"))
            await self.request(action, {}, app=default, status=404)
            for client, headers in (
                (("192.0.2.1", 443), {"Authorization": "Bearer fixture-token"}),
                (("127.0.0.1", 1234), {"Tailscale-User-Login": "fixture@example.invalid"}),
                (("127.0.0.1", 1234), {"Forwarded": "for=192.0.2.1"}),
                (("127.0.0.1", 1234), {"Origin": "https://outside.example.invalid"}),
            ):
                error = await self.request(action, {}, status=403, client=client, headers=headers)
                self.assertEqual(error["code"], "forbidden")
        error = await self.request("import-to-user/preview", {"private": "x" * 8192}, status=413)
        self.assertEqual(error["code"], "request_too_large")

        with patch("harness_asset_manager.api.app.native_publication_available", return_value=False):
            unsupported = self.make_app(transfers=True)
        listing = await self.request("", app=unsupported, method="GET", project="")
        self.assertFalse(listing["transferWritesAvailable"])
        self.assertFalse(listing["userImportWritesAvailable"])
        self.assertFalse(listing["preferenceCopyWritesAvailable"])
        await self.request("inventory/claude/agents", app=unsupported, method="GET")
        error = await self.request("import-to-user/preview", self.import_body(), app=unsupported, status=503)
        self.assertEqual(error["code"], "capability_unavailable")

    async def test_local_import_switch_is_live_and_invalidates_outstanding_reviews(self) -> None:
        app = self.make_app(imports=False)
        source = self.put(self.root_a / ".claude/agents/test.md", _AGENT)
        body = self.import_body()
        paths = self.container.paths
        update_project_write_settings(paths, {"enable_project_preference_copies": True})

        async def switch(value, *, status=200, **kwargs):
            return await self.request("user-imports", {"enabled": value}, project="write-settings", method="PUT",
                                      app=app, status=status, **kwargs)

        await self.request("import-to-user/preview", body, app=app, status=404)
        await switch(True, status=403, headers={"Tailscale-User-Login": "fixture@example.invalid"})
        await switch(True, status=403, headers={"Origin": "https://outside.example.invalid"})
        await switch("true", status=422)
        self.assertFalse(read_project_write_settings(paths).enable_project_user_imports)

        enabled = await switch(True)
        self.assertEqual(enabled["userImports"], {"configured": True, "available": True, "reason": "available"})
        listing = await self.request("", project="", method="GET", app=app)
        self.assertTrue(listing["userImportWritesAvailable"])
        self.assertTrue(listing["preferenceCopyWritesAvailable"])
        self.assertFalse(listing["transferWritesAvailable"])
        self.assertTrue(read_project_write_settings(paths).enable_project_user_imports)

        review = await self.request("import-to-user/preview", body, app=app)
        apply = self.apply_body(body, review)
        disabled = await switch(False)
        self.assertEqual(disabled["userImports"], {"configured": False, "available": False, "reason": "disabled"})
        await self.request("import-to-user/apply", apply, app=app, status=404)
        self.assertFalse(read_project_write_settings(paths).enable_project_user_imports)
        self.assertTrue(read_project_write_settings(paths).enable_project_preference_copies)

        await switch(True)
        refused = await self.request("import-to-user/apply", apply, app=app, status=409)
        self.assertEqual(refused["code"], "stale_preview")
        destination = self.container.agents_store.path_for("test")
        self.assertFalse(destination.exists())
        fresh = await self.request("import-to-user/preview", body, app=app)
        await self.request("import-to-user/apply", self.apply_body(body, fresh), app=app)
        self.assertEqual(destination.read_bytes(), _AGENT)
        self.assertEqual(source.read_bytes(), _AGENT)
        self.assertFalse((self.spec.home / ".claude/agents/test.md").exists())

    async def test_git_backed_user_library_allows_imports_but_nested_repositories_do_not(self) -> None:
        data = self.container.paths.data_dir
        git(data, "init", "-q")
        source = self.put(self.root_a / ".claude/agents/test.md", _AGENT)
        app = self.make_app(imports=False)
        enabled = await self.request("user-imports", {"enabled": True}, project="write-settings", method="PUT", app=app)
        self.assertTrue(enabled["userImports"]["available"])

        body = self.import_body()
        reviewed = await self.request("import-to-user/preview", body, app=app)
        await self.request("import-to-user/apply", self.apply_body(body, reviewed), app=app)
        canonical = self.container.agents_store.path_for("test")
        self.assertEqual(canonical.read_bytes(), source.read_bytes())
        self.assertTrue((self.local / "user-import-receipts/agents/test.json").is_file())
        self.assertFalse((data / "user-import-receipts").exists())

        next_body = self.import_body(slug="next")
        next_review = await self.request("import-to-user/preview", next_body, app=app)
        git(canonical.parent, "init", "-q")
        await self.request("import-to-user/apply", self.apply_body(next_body, next_review), app=app, status=422)
        refused = await self.request("import-to-user/preview", next_body, app=app, status=503)
        self.assertEqual(refused["code"], "unsafe_storage")
        self.assertFalse(self.container.agents_store.path_for("next").exists())

        await self.request("", {"root": str(data), "name": "User store", "enabledHarnesses": ["claude"]},
                           app=app, project="", status=201)
        await self.request("import-to-user/preview", next_body, app=app, status=422)

        git(self.local, "init", "-q")
        unsupported = self.make_app()
        listing = await self.request("", project="", method="GET", app=unsupported)
        self.assertFalse(listing["userImportWritesAvailable"])

    async def test_live_switches_update_the_managed_daemon_restart_snapshot(self) -> None:
        env = self.spec.env()
        state = RuntimeState(
            pid=os.getpid(), host="127.0.0.1", port=8000, base_url="http://127.0.0.1:8000",
            version="fixture", executable="/fixture/ham", started_at=0,
            launch=RuntimeLaunchOptions(
                project_writes=ProjectWriteOptions(True, True, True), allow_remote=False,
                trusted_hosts=(), frontend_dist=None, store_dir=None, tailnet=False,
                tailnet_port=7443, hermes_compat=False,
            ),
        )
        write_runtime_state(state, env)
        app = self.make_app(transfers=True)
        for capability in ("user-imports", "asset-changes"):
            await self.request(capability, {"enabled": False}, project="write-settings", method="PUT", app=app)
        updated = load_runtime_state(env)
        assert updated is not None and updated.launch is not None
        self.assertEqual(updated.launch.project_writes, ProjectWriteOptions(False, False, True))
        self.assertEqual(updated.pid, state.pid)

    async def test_import_refreshes_an_already_cached_skills_inventory(self) -> None:
        self.container.skills_read_models.snapshot_ttl_seconds = 60.0
        self.assertNotIn("test", self.container.skills_queries.managed_skill_names())
        self.put(self.root_a / ".claude/skills/test/SKILL.md", _SKILL)
        body = self.import_body(family="skills")
        reviewed = await self.request("import-to-user/preview", body)
        await self.request("import-to-user/apply", self.apply_body(body, reviewed))
        self.assertIn("test", self.container.skills_queries.managed_skill_names())

    async def test_all_import_families_publish_canonical_only(self) -> None:
        self.put(self.spec.home / ".claude/agents/unrelated.md", _AGENT)
        self.put(self.spec.home / ".claude/commands/unrelated.md", _COMMAND)
        self.put(self.spec.home / ".claude/skills/unrelated/SKILL.md", _SKILL)
        live_roots = (self.spec.home / ".claude", self.spec.codex_root)
        live_before = [file_snapshot(path) for path in live_roots]
        self.put(self.root_a / ".claude/agents/test.md", _AGENT)
        self.put(self.root_a / ".claude/commands/test.md", _COMMAND)
        self.put(self.root_a / ".claude/skills/test/SKILL.md", _SKILL)
        binary = self.put(self.root_a / ".claude/skills/test/tool.bin", b"\0\xff")
        binary.chmod(0o755)
        self.put(self.root_a / ".agents/skills/test/SKILL.md", _SKILL)
        checkout_before = file_snapshot(self.root_a)
        commands = self.container.slash_command_store
        if commands.paths.root.exists():
            shutil.rmtree(commands.paths.root)
        self.assertFalse(commands.lock_path.parent.exists())

        for family, slug, harness, path in (
            ("agents", "test", "claude", self.container.agents_store.path_for("test")),
            ("slash_commands", "test", "claude", commands.command_path("test")),
            ("skills", "test", "claude", self.container.skills_store.root / "test"),
            ("skills", "codex-test", "codex", self.container.skills_store.root / "codex-test"),
        ):
            body = self.import_body(family=family, slug=slug, harness=harness)
            reviewed = await self.request("import-to-user/preview", body)
            self.assertEqual(reviewed["destination"], body["destination"])
            self.assertEqual(reviewed["destinationPath"], str(path))
            self.assertEqual(reviewed["effect"], "create")
            self.assertNotIn("private-fixture-", json.dumps(reviewed))
            self.assertFalse(path.exists())
            response = await self.request("import-to-user/apply", self.apply_body(body, reviewed))
            self.assertEqual(response["affected"], [{
                "locator": body["destination"], "resultingDigest": reviewed["pin"]["installedDigest"],
            }])
            receipt_path = self.local / f"user-import-receipts/{family}/{slug}.json"
            receipt = json.loads(receipt_path.read_bytes())
            self.assertEqual(receipt["canonicalDigest"], reviewed["pin"]["installedDigest"])
            self.assertEqual(receipt["importedFrom"]["projectId"], self.project_a)
            self.assertEqual(receipt_path.stat().st_mode & 0o777, 0o600)
            error = await self.request("import-to-user/preview", body, status=409)
            self.assertEqual(error["code"], "collision")

        self.assertEqual(self.container.agents_store.path_for("test").read_bytes(), _AGENT)
        self.assertEqual(tomllib.loads(commands.command_path("test").read_text())["prompt"], "private-fixture-command")
        new_binary = self.container.skills_store.root / "test/tool.bin"
        self.assertEqual(new_binary.read_bytes(), binary.read_bytes())
        self.assertEqual(new_binary.stat().st_mode & 0o777, 0o755)
        self.assertTrue(commands.lock_path.is_file())
        self.assertFalse(self.container.paths.bindings_ledger_path.exists())
        self.assertFalse(self.container.paths.slash_command_sync_state_path.exists())
        self.assertFalse(self.container.paths.skills_store_manifest.exists())
        self.assertEqual([file_snapshot(path) for path in live_roots], live_before)
        self.assertEqual(file_snapshot(self.root_a), checkout_before)
        self.assertFalse((self.container.paths.data_dir / "user-import-receipts").exists())

    async def test_import_confirmation_pair_binding_expiry_and_one_shot(self) -> None:
        self.put(self.root_a / ".claude/agents/test.md", _AGENT)
        self.put(self.root_b / ".claude/agents/test.md", _AGENT)
        body = self.import_body()
        wrong_project = self.import_body(project=self.project_b)
        await self.request("import-to-user/preview", wrong_project, status=422)
        unknown_project = str(uuid4())
        await self.request("import-to-user/preview", self.import_body(project=unknown_project), project=unknown_project,
                           status=404)
        reviewed = await self.request("import-to-user/preview", body)
        apply = self.apply_body(body, reviewed)
        for value in (False, 1, "true"):
            await self.request("import-to-user/apply", {**apply, "confirmed": value}, status=422)
        await self.request("import-to-user/apply", {key: val for key, val in apply.items() if key != "confirmed"}, status=422)
        for altered, project in (
            ({"source": wrong_project["source"]}, self.project_b),
            ({"source": self.asset(self.project_a, slug="another")}, self.project_a),
            ({"destination": self.asset(None, slug="another")}, self.project_a),
        ):
            error = await self.request("import-to-user/apply", {**apply, **altered}, project=project, status=409)
            self.assertEqual(error["code"], "stale_preview")
        self.assertFalse(self.container.agents_store.path_for("test").exists())
        restarted = self.make_app()
        error = await self.request("import-to-user/apply", apply, app=restarted, status=409)
        self.assertEqual(error["code"], "stale_preview")

        args = {"headers": {"Host": "localhost", "Content-Type": "application/json"}, "body": json.dumps(apply)}
        path = f"/api/projects/{self.project_a}/import-to-user/apply"
        responses = await asyncio.gather(*(asgi_request(self.app, "POST", path, **args) for _ in range(2)))
        self.assertEqual(sorted(code for code, _, _ in responses), [200, 409])

        body = self.import_body(slug="expired")
        with patch.object(user_imports, "_TOKEN_TTL", 0):
            reviewed = await self.request("import-to-user/preview", body)
        error = await self.request("import-to-user/apply", self.apply_body(body, reviewed), status=409)
        self.assertEqual(error["code"], "stale_preview")
        self.assertFalse(self.container.agents_store.path_for("expired").exists())

    async def test_import_no_follow_setup_and_recovery_cannot_replay_prefix(self) -> None:
        self.put(self.root_a / ".claude/agents/test.md", _AGENT)
        self.put(self.root_a / ".claude/commands/test.md", _COMMAND)
        commands = self.container.slash_command_store
        if commands.paths.root.exists():
            shutil.rmtree(commands.paths.root)
        outside = self.spec.home / "outside"
        outside.mkdir()
        commands.paths.root.symlink_to(outside)
        error = await self.request("import-to-user/preview", self.import_body(family="slash_commands"), status=503)
        self.assertEqual(error["error"], "User binding reservations could not be verified.")
        self.assertEqual(list(outside.iterdir()), [])

        body = self.import_body()
        reviewed = await self.request("import-to-user/preview", body)
        call_rename = filesystem._NativeRename.__call__

        def stop_receipt(rename, src, source, dst, target, *, exchange):
            if target == "test.json":
                raise OSError("fixture-private-interruption")
            return call_rename(rename, src, source, dst, target, exchange=exchange)

        with patch.object(filesystem._NativeRename, "__call__", stop_receipt):
            error = await self.request("import-to-user/apply", self.apply_body(body, reviewed), status=409)
        self.assertEqual(error["code"], "recovery_required")
        self.assertNotIn("fixture-private-interruption", json.dumps(error))
        self.assertEqual(self.container.agents_store.path_for("test").read_bytes(), _AGENT)

        restarted = self.make_app()
        service = restarted.state.get_project_effects(self.container).imports
        (transaction,) = service.pending()
        with self.assertRaises(MutationError) as interrupted:
            service.confirm_published(UserAsset("agents", "test"), transaction)
        self.assertEqual(interrupted.exception.code, "recovery_required")
        error = await self.request("import-to-user/preview", self.import_body(slug="second"), app=restarted, status=409)
        self.assertEqual(error["code"], "recovery_required")
        self.assertFalse((self.local / "user-import-receipts/agents/test.json").exists())

    async def test_fully_published_import_requires_matching_recovery_destination(self) -> None:
        self.put(self.root_a / ".claude/agents/test.md", _AGENT)
        body = self.import_body()
        reviewed = await self.request("import-to-user/preview", body)
        write = filesystem._write

        def stop_completion(fd, name, content, mode=0o600):
            if name == "complete":
                raise OSError("fixture-private-interruption")
            return write(fd, name, content, mode)

        with patch.object(filesystem, "_write", stop_completion):
            error = await self.request("import-to-user/apply", self.apply_body(body, reviewed), status=409)
        self.assertEqual(error["code"], "recovery_required")
        restarted = self.make_app()
        service = restarted.state.get_project_effects(self.container).imports
        (transaction,) = service.pending()
        with self.assertRaises(MutationError) as wrong:
            service.confirm_published(UserAsset("agents", "other"), transaction)
        self.assertEqual(wrong.exception.code, "recovery_required")
        service.confirm_published(UserAsset("agents", "test"), transaction)
        self.assertEqual(service.pending(), ())

    async def test_preference_allowlist_exact_patch_noop_and_scoped_apply(self) -> None:
        source_path = self.put(self.root_a / ".claude/settings.json", _SETTINGS)
        user_bytes = _SETTINGS.replace(b"true", b"false", 1).replace(b"false, \"env\"", b"true, \"env\"")
        self.put(self.user_settings, user_bytes)
        body = self.preference_body(self.project_a, None)
        reviewed = await self.request("copy-preferences/preview", body)
        self.assertEqual(reviewed["effect"], "patch")
        self.assertNotIn("fixture-value", json.dumps(reviewed))
        apply = self.apply_body(body, reviewed)
        self.put(self.root_a / ".claude/agents/test.md", _AGENT)
        import_review = await self.request("import-to-user/preview", self.import_body())
        error = await self.request("copy-preferences/apply", {**apply, "token": import_review["token"]}, status=409)
        self.assertEqual(error["code"], "stale_preview")
        await self.request("copy-preferences/apply", {**apply, "confirmed": 1}, status=422)
        await self.request("copy-preferences/apply", apply, project=self.project_b, status=422)
        wrong = self.preference_body(self.project_b, None)
        error = await self.request("copy-preferences/apply", self.apply_body(wrong, reviewed), project=self.project_b,
                                   status=409)
        self.assertEqual(error["code"], "stale_preview")
        wrong = self.preference_body(self.project_a, None, keys=("showTurnDuration",))
        error = await self.request("copy-preferences/apply", self.apply_body(wrong, reviewed), status=409)
        self.assertEqual(error["code"], "stale_preview")
        error = await self.request("copy-preferences/apply", apply, app=self.make_app(), status=409)
        self.assertEqual(error["code"], "stale_preview")
        result = await self.request("copy-preferences/apply", apply)
        self.assertEqual(result["affected"][0]["locator"], body["destination"])
        self.assertEqual(self.user_settings.read_bytes(), _SETTINGS)
        self.assertEqual(source_path.read_bytes(), _SETTINGS)
        self.assertTrue(self.user_settings.with_suffix(".json.lock").is_file())
        error = await self.request("copy-preferences/apply", apply, status=409)
        self.assertEqual(error["code"], "stale_preview")

        before = self.user_settings.stat()
        reviewed = await self.request("copy-preferences/preview", body)
        self.assertEqual(reviewed["effect"], "no_change")
        self.assertEqual(await self.request("copy-preferences/apply", self.apply_body(body, reviewed)), {"affected": []})
        self.assertEqual(self.user_settings.read_bytes(), _SETTINGS)
        self.assertEqual((self.user_settings.stat().st_ino, self.user_settings.stat().st_mtime_ns),
                         (before.st_ino, before.st_mtime_ns))

        reversed_body = self.preference_body(None, self.project_b, keys=("spinnerTipsEnabled",))
        empty_settings = self.root_b / ".claude/settings.json"
        reviewed = await self.request("copy-preferences/preview", reversed_body, project=self.project_b)
        self.assertFalse(empty_settings.parent.exists())
        self.assertEqual(reviewed["effect"], "create")
        await self.request("copy-preferences/apply", self.apply_body(reversed_body, reviewed), project=self.project_b)
        self.assertEqual(json.loads(empty_settings.read_bytes()), {"spinnerTipsEnabled": False})
        self.assertFalse((empty_settings.parent / "settings.json.lock").exists())

    async def test_preference_validation_expiry_and_native_lock(self) -> None:
        source_path = self.put(self.root_a / ".claude/settings.json", _SETTINGS)
        before = b'{"showTurnDuration":false,"spinnerTipsEnabled":false}\n'
        self.put(self.user_settings, before)
        body = self.preference_body(self.project_a, None)
        for keys in (("hooks",), ("showTurnDuration", "showTurnDuration")):
            await self.request("copy-preferences/preview", self.preference_body(self.project_a, None, keys=keys), status=422)
        for invalid in (
            b'{"showTurnDuration":1,"spinnerTipsEnabled":false}',
            b'{"showTurnDuration":true,"spinnerTipsEnabled":false,"env":{"k":1,"k":2}}',
            b'{"showTurnDuration":"fixture-raw-value"}',
            b'x' * (1024 * 1024 + 1),
        ):
            source_path.write_bytes(invalid)
            error = await self.request("copy-preferences/preview", body, status=422)
            self.assertNotIn("fixture-raw-value", json.dumps(error))
        source_path.write_bytes(_SETTINGS)
        with patch.object(preferences, "_PREVIEW_LIFETIME", timedelta()):
            reviewed = await self.request("copy-preferences/preview", body)
        error = await self.request("copy-preferences/apply", self.apply_body(body, reviewed), status=409)
        self.assertEqual(error["code"], "stale_preview")
        self.assertEqual(self.user_settings.read_bytes(), before)

        reviewed = await self.request("copy-preferences/preview", body)
        lock_reached = Event()
        lock_path = self.user_settings.with_suffix(".json.lock")
        native_lock = project_effects.publication_locks

        @contextmanager
        def observed_lock(paths, **options):
            self.assertEqual(paths, (lock_path,))
            lock_reached.set()
            with native_lock(paths, **options):
                yield

        outside_edit = before.replace(b"}", b',"outside":true}')
        with patch.object(project_effects, "publication_locks", observed_lock):
            with file_lock(lock_path):
                task = asyncio.create_task(self.request("copy-preferences/apply", self.apply_body(body, reviewed), status=409))
                self.assertTrue(await asyncio.to_thread(lock_reached.wait, 5))
                self.assertFalse(task.done())
                self.user_settings.write_bytes(outside_edit)
            error = await task
        self.assertEqual(error["code"], "stale_preview")
        self.assertEqual(self.user_settings.read_bytes(), outside_edit)

    async def test_preference_pending_uses_checkout_journal_and_purpose(self) -> None:
        self.put(self.user_settings, _SETTINGS)
        path = self.put(self.root_a / ".claude/settings.json", b'{"showTurnDuration":false}\n')
        body = self.preference_body(None, self.project_a, keys=("showTurnDuration",))
        reviewed = await self.request("copy-preferences/preview", body)
        call_rename = filesystem._NativeRename.__call__

        def stop_settings(rename, src, source, dst, target, *, exchange):
            if target == "settings.json":
                raise OSError("fixture-private-interruption")
            return call_rename(rename, src, source, dst, target, exchange=exchange)

        with patch.object(filesystem._NativeRename, "__call__", stop_settings):
            error = await self.request("copy-preferences/apply", self.apply_body(body, reviewed), status=409)
        self.assertEqual(error["code"], "recovery_required")
        self.assertNotIn("fixture-private-interruption", json.dumps(error))
        restarted = self.make_app()
        inventory = await self.request("inventory/claude/configs", app=restarted, method="GET")
        self.assertTrue(inventory["recoveryRequired"])
        error = await self.request("copy-preferences/preview", body, app=restarted, status=409)
        self.assertEqual(error["code"], "recovery_required")
        project = self.container.projects.get(UUID(self.project_a))
        journal = restarted.state.get_project_effects(self.container).storage.journal_for(project.id, project.root, project.identity.root)
        (transaction,) = journal.pending()
        for options in ({}, {"purpose": "copy_preferences", "confirm_published": frozenset({PurePosixPath(".claude/settings.json")})}):
            with self.assertRaises(MutationError) as interrupted:
                journal.recover(transaction, **options)
            self.assertEqual(interrupted.exception.code, "recovery_required")
        self.assertEqual(path.read_bytes(), b'{"showTurnDuration":false}\n')

    async def test_published_preference_recovery_and_project_destination_anchor(self) -> None:
        self.put(self.root_a / ".claude/settings.json", _SETTINGS)
        body = self.preference_body(self.project_a, self.project_b, keys=("showTurnDuration",))
        await self.request("copy-preferences/preview", body, status=422)
        reviewed = await self.request("copy-preferences/preview", body, project=self.project_b)
        write = filesystem._write

        def stop_completion(fd, name, content, mode=0o600):
            if name == "complete":
                raise OSError("fixture-private-interruption")
            return write(fd, name, content, mode)

        apply = self.apply_body(body, reviewed)
        await self.request("copy-preferences/apply", apply, status=422)
        with patch.object(filesystem, "_write", stop_completion):
            error = await self.request("copy-preferences/apply", apply, project=self.project_b, status=409)
        self.assertEqual(error["code"], "recovery_required")
        target = self.root_b / ".claude/settings.json"
        self.assertEqual(json.loads(target.read_bytes()), {"showTurnDuration": True})
        restarted = self.make_app()
        project = self.container.projects.get(UUID(self.project_b))
        journal = restarted.state.get_project_effects(self.container).storage.journal_for(project.id, project.root, project.identity.root)
        (transaction,) = journal.pending()
        with self.assertRaises(MutationError) as wrong_purpose:
            journal.recover(transaction)
        self.assertEqual(wrong_purpose.exception.code, "recovery_required")
        journal.recover(
            transaction, purpose="copy_preferences", confirm_published=frozenset({PurePosixPath(".claude")}),
        )
        self.assertEqual(journal.pending(), ())

    async def test_symlinked_storage_disables_import_capability(self) -> None:
        unsafe_data = self.spec.root / "unsafe-data"
        unsafe_data.symlink_to(self.container.paths.data_dir)
        container = replace(self.container, paths=replace(self.container.paths, data_dir=unsafe_data))
        app = create_app(container, enable_project_user_imports=True)
        listing = await self.request("", app=app, method="GET", project="")
        self.assertFalse(listing["userImportWritesAvailable"])
