from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from uuid import uuid4

from harness_asset_manager.application.projects.contracts import (
    RevisionFile,
    revision_digest,
)
from harness_asset_manager.application.projects.lockfile import (
    LOCKFILE_NAME,
    InstallPin,
    encode_lockfile,
)
from harness_asset_manager.application.projects.registry import Project
from tests.integration.test_api_token import asgi_request
from tests.support.app_harness import AppTestHarness
from tests.unit.test_project_registry import file_snapshot, git


@unittest.skipUnless(os.open in os.supports_dir_fd, "requires descriptor-relative file APIs")
class ProjectRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def test_registry_crud_is_local_and_preserves_user_response(self) -> None:
        with AppTestHarness(trusted_hosts=("machine.example.test",), api_token="fixture-token") as harness:
            app = harness.server.server.config.app

            async def request(method, path, *, body=None, headers=None, client=("127.0.0.1", 51234)):
                return await asgi_request(
                    app, method, path, client=client,
                    headers={"Host": "localhost", "Content-Type": "application/json", **(headers or {})},
                    body=json.dumps(body) if body is not None else None,
                )

            root = harness.spec.home / "example-checkout"
            root.mkdir()
            git(root, "init", "-q")
            state = harness.container.paths.data_dir
            user_before = await request("GET", "/api/settings")
            self.assertEqual(user_before[0], 200)
            before = [file_snapshot(path) for path in (root, state)]
            body = {"root": str(root), "name": "Fixture", "enabledHarnesses": ["claude"]}
            for headers, client in [
                ({"Host": "machine.example.test", "Tailscale-User-Login": "fixture@example.invalid"}, ("127.0.0.1", 5)),
                ({"Authorization": "Bearer fixture-token"}, ("192.0.2.1", 5)),
                ({"Tailscale-User-Login": "fixture@example.invalid"}, ("127.0.0.1", 5)),
                ({"Origin": "https://machine.example.test"}, ("127.0.0.1", 5)),
                ({"X-Forwarded-For": "192.0.2.1"}, ("127.0.0.1", 5)),
            ]:
                with self.subTest(headers=headers, client=client):
                    denied = await request("POST", "/api/projects", body=body, headers=headers, client=client)
                    self.assertEqual(denied[0], 403)
                    self.assertEqual(json.loads(denied[2])["code"], "forbidden")
            remote_auth = {"Host": "machine.example.test", "Tailscale-User-Login": "fixture@example.invalid"}
            self.assertEqual((await request("GET", "/api/projects", headers=remote_auth))[0], 403)
            remote_user = await request("GET", "/api/settings", headers=remote_auth)
            self.assertEqual((remote_user[0], json.loads(remote_user[2])), (200, json.loads(user_before[2])))

            initial = await request("GET", "/api/projects")
            self.assertEqual(initial[0], 200)
            listing = json.loads(initial[2])
            self.assertEqual(listing["projects"], [])
            self.assertEqual(len(listing["targets"]), 5)
            self.assertTrue(all(target["verification"] == "pending" for target in listing["targets"]))
            invalid = await request("POST", "/api/projects", body={**body, "enabledHarnesses": ["pi"]})
            self.assertEqual(invalid[0], 422)
            self.assertNotIn(str(root), invalid[2])
            self.assertEqual(harness.container.projects.list(), [])

            response = await request("POST", "/api/projects", body=body, headers={"Origin": "http://localhost:5173"})
            self.assertEqual(response[0], 201, response[2])
            project = json.loads(response[2])
            self.assertEqual(project["root"], str(root.resolve()))
            detail = "/api/projects/" + project["id"]
            alias = root.with_name("checkout-alias")
            alias.symlink_to(root, target_is_directory=True)
            duplicate = await request("POST", "/api/projects", body={**body, "root": str(alias)})
            self.assertEqual((duplicate[0], json.loads(duplicate[2])), (200, project))
            status, _, updated = await request("PATCH", detail, body={"name": "Updated", "enabledHarnesses": []})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(updated), {**project, "name": "Updated", "enabledHarnesses": []})
            self.assertEqual((await request("GET", detail + "/inventory/claude/skills"))[0], 422)
            self.assertEqual((await request("POST", detail + "/apply", body={"token": "example"}))[0], 404)
            self.assertEqual((await request("DELETE", detail))[0], 204)
            missing = await request("DELETE", detail)
            self.assertEqual((missing[0], json.loads(missing[2])["code"]), (404, "not_found"))
            self.assertEqual([file_snapshot(path) for path in (root, state)], before)
            user_after = await request("GET", "/api/settings")
            self.assertEqual((user_after[0], json.loads(user_after[2])), (200, json.loads(user_before[2])))

    async def test_inventory_reads_pins_issues_and_allowlisted_preferences_without_writes(self) -> None:
        with AppTestHarness(api_token="fixture-token") as harness:
            app = harness.server.server.config.app
            def add_project(name: str) -> tuple[Path, Project]:
                root = harness.spec.home / f"checkout-{name}"
                root.mkdir()
                git(root, "init", "-q")
                package = root / ".claude/skills/demo"
                package.mkdir(parents=True)
                (package / "SKILL.md").write_text(f"# Demo {name}\n")
                project, _ = harness.container.projects.register(str(root), name, ("claude",))
                return root, project

            root_a, project_a = add_project("a")
            root_b, project_b = add_project("b")
            (root_a / ".claude/skills/bad name").mkdir()
            (root_a / ".claude/settings.json").write_text('{"showTurnDuration":false,"env":{"SECRET":"fixture-secret"}}')
            digest = revision_digest((RevisionFile("SKILL.md", b"# Demo a\n", False),))
            pin = InstallPin("claude", "skills", "demo", uuid4(), digest, digest)
            (root_a / LOCKFILE_NAME).write_bytes(encode_lockfile((pin,)))
            (root_b / LOCKFILE_NAME).write_text('{"schemaVersion":2,"installs":[]}')
            observed_paths = (root_a, root_b, harness.container.paths.data_dir)
            before = [file_snapshot(path) for path in observed_paths]
            a = f"/api/projects/{project_a.id}/inventory/claude"
            b = f"/api/projects/{project_b.id}/inventory/claude"

            async def read(path: str) -> dict:
                status, _, body = await asgi_request(app, "GET", path, headers={"Host": "localhost"})
                self.assertEqual(status, 200, body)
                return json.loads(body)

            inventory_a, inventory_b = await read(a + "/skills"), await read(b + "/skills")
            asset_a, asset_b = inventory_a["items"][0], inventory_b["items"][0]
            self.assertEqual(asset_a["locator"]["scope"]["projectId"], str(project_a.id))
            self.assertEqual(asset_b["locator"]["scope"]["projectId"], str(project_b.id))
            self.assertEqual(asset_a["localStatus"], "pinned")
            self.assertEqual(asset_a["pin"]["installedDigest"], digest)
            self.assertIsNone(asset_b["pin"])
            self.assertEqual(inventory_a["issues"][0]["relativePath"], ".claude/skills/bad name")
            self.assertEqual(inventory_b["issues"][0]["relativePath"], LOCKFILE_NAME)
            self.assertEqual((await read(a + "/configs"))["values"], {"showTurnDuration": False})
            remote = await asgi_request(
                app, "GET", a + "/skills", client=("192.0.2.10", 50000),
                headers={"Host": "localhost", "Authorization": "Bearer fixture-token"},
            )
            self.assertEqual(remote[0], 403)
            self.assertEqual([file_snapshot(path) for path in observed_paths], before)

    async def test_allow_remote_does_not_open_project_routes(self) -> None:
        with AppTestHarness(allow_remote=True, api_token="fixture-token") as harness:
            args = {
                "headers": {"Host": "public.example.test", "Authorization": "Bearer fixture-token"},
                "client": ("192.0.2.10", 50000),
            }
            app = harness.server.server.config.app
            self.assertEqual((await asgi_request(app, "GET", "/api/projects", **args))[0], 403)
            self.assertEqual((await asgi_request(app, "GET", "/api/settings", **args))[0], 200)
