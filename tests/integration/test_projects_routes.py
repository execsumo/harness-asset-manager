from __future__ import annotations

import json
import os
import unittest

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
            self.assertEqual((await request("GET", detail + "/inventory/claude/skills"))[0], 404)
            self.assertEqual((await request("POST", detail + "/apply", body={"token": "example"}))[0], 404)
            self.assertEqual((await request("DELETE", detail))[0], 204)
            missing = await request("DELETE", detail)
            self.assertEqual((missing[0], json.loads(missing[2])["code"]), (404, "not_found"))
            self.assertEqual([file_snapshot(path) for path in (root, state)], before)
            user_after = await request("GET", "/api/settings")
            self.assertEqual((user_after[0], json.loads(user_after[2])), (200, json.loads(user_before[2])))

    async def test_allow_remote_does_not_open_project_routes(self) -> None:
        with AppTestHarness(allow_remote=True, api_token="fixture-token") as harness:
            args = {
                "headers": {"Host": "public.example.test", "Authorization": "Bearer fixture-token"},
                "client": ("192.0.2.10", 50000),
            }
            app = harness.server.server.config.app
            self.assertEqual((await asgi_request(app, "GET", "/api/projects", **args))[0], 403)
            self.assertEqual((await asgi_request(app, "GET", "/api/settings", **args))[0], 200)
