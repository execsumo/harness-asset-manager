from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch
from uuid import UUID, uuid4

from harness_asset_manager.application.projects import filesystem
from harness_asset_manager.application.projects.contracts import (
    RevisionFile,
    revision_digest,
)
from harness_asset_manager.application.projects.filesystem import Write
from harness_asset_manager.application.projects.lockfile import (
    LOCKFILE_NAME,
    InstallPin,
    encode_lockfile,
)
from harness_asset_manager.application.projects.publication_storage import (
    PublicationStorage,
)
from harness_asset_manager.application.projects.registry import Project, registry_path
from harness_asset_manager.errors import MutationError
from tests.integration.test_api_token import asgi_request
from tests.support.app_harness import AppTestHarness
from tests.unit.test_project_filesystem import identity, stamp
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
            other = root.with_name("other-checkout")
            other.mkdir()
            git(other, "init", "-q")
            self.assertEqual((await request("POST", detail + "/relink", body={"root": str(other)}))[0], 409)
            self.assertEqual((await request("POST", "/api/projects", body={**body, "root": str(other)}))[0], 201)
            alias.unlink()
            alias.symlink_to(other, target_is_directory=True)
            denied = await request("POST", detail + "/relink", body={"root": str(alias)})
            self.assertEqual(denied[0], 409)
            self.assertIn("another registered project", denied[2])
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

    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires native guarded publication")
    async def test_recovery_confirms_only_matching_published_journal_and_retains_backups(self) -> None:
        with AppTestHarness(allow_remote=True, api_token="fixture-token") as harness:
            app = harness.server.server.config.app
            root = harness.spec.home / "checkout"
            root.mkdir()
            git(root, "init", "-q")
            project, _ = harness.container.projects.register(str(root), "Checkout", ("claude",))
            path = f"/api/projects/{project.id}/recovery"
            paths = harness.container.paths
            local = registry_path(paths.state_dir, paths.data_dir, paths.default_data_dir)
            assert local is not None
            storage = PublicationStorage(local.parent)

            async def request(method, endpoint, body=None, *, remote=False):
                return await asgi_request(
                    app, method, endpoint,
                    headers={"Host": "localhost", "Content-Type": "application/json",
                             "Authorization": "Bearer fixture-token"},
                    client=("192.0.2.10" if remote else "127.0.0.1", 50000),
                    body=json.dumps(body) if body is not None else None,
                )

            self.assertEqual(json.loads((await request("GET", path))[2])["transactions"], [])
            self.assertFalse((local.parent / "project-publication").exists())
            publisher = storage.journal_for(project.id, project.root, project.identity.root)
            tx_root = local.parent / "project-publication" / project.id.hex
            relative = PurePosixPath(".claude/settings.json")
            settings = root / relative
            write = filesystem._write

            def interrupt_before_complete(fd, name, content, mode=0o600):
                if name == "complete":
                    raise OSError("fixture interruption after final rename")
                write(fd, name, content, mode)

            async def recover_published(changes, expected_paths, expected_backup=None, *, purpose="copy_preferences"):
                with patch.object(filesystem, "_write", side_effect=interrupt_before_complete):
                    with self.assertRaises(MutationError) as failure:
                        publisher.apply(changes, purpose=purpose, before_publish=lambda _: None)
                self.assertEqual(failure.exception.code, "recovery_required")
                status, _, raw = await request("GET", path)
                self.assertEqual(status, 200)
                (entry,) = json.loads(raw)["transactions"]
                self.assertEqual((entry["purpose"], entry["status"], entry["relativePaths"]),
                                 (purpose, "confirmable", expected_paths))
                self.assertEqual(entry["retainedPath"], f"project-publication/{project.id.hex}/{UUID(entry['transactionId']).hex}")
                self.assertNotIn("private-fixture", raw)
                self.assertNotIn(str(tx_root), raw)
                transaction = tx_root / UUID(entry["transactionId"]).hex
                confirmation = f"{path}/{entry['transactionId']}/confirm"
                self.assertEqual((await request("GET", path, remote=True))[0], 403)
                self.assertEqual((await request("POST", confirmation, {"confirmed": True}, remote=True))[0], 403)
                self.assertEqual((await request("POST", confirmation, {"confirmed": False}))[0], 422)
                self.assertFalse((transaction / "complete").exists())
                before = file_snapshot(transaction)
                transaction.chmod(0o755)
                self.assertEqual((await request("POST", confirmation, {"confirmed": True}))[0], 409)
                self.assertEqual(file_snapshot(transaction), before)
                transaction.chmod(0o700)
                self.assertEqual((await request("POST", confirmation, {"confirmed": True}))[0], 204)
                self.assertEqual((await request("POST", confirmation, {"confirmed": True}))[0], 204)
                self.assertEqual(file_snapshot(transaction), {**before, "complete": b""})
                if expected_backup is not None:
                    self.assertEqual((transaction / "0").read_bytes(), expected_backup)
                self.assertEqual(json.loads((await request("GET", path))[2])["transactions"], [])

            initial = b'{"showTurnDuration":true,"example":"private-fixture"}'
            await recover_published((Write(
                relative.parent, project.identity.root, None, (RevisionFile(relative.name, initial, False),), 0o700,
            ),), [".claude"])
            self.assertEqual(settings.read_bytes(), initial)
            updated = b'{"showTurnDuration":false,"example":"private-fixture"}'
            await recover_published((Write(
                relative, identity(settings.parent), stamp(settings), updated, 0o644,
            ),), [".claude/settings.json"], initial)
            self.assertEqual(settings.read_bytes(), updated)

            agents = root / ".claude/agents"
            lockfile = root / LOCKFILE_NAME
            initial_asset = RevisionFile("installed.md", b"initial asset", False)
            digest = revision_digest((initial_asset,))
            pin = InstallPin("claude", "agents", "installed", uuid4(), digest, digest)
            await recover_published((
                Write(PurePosixPath(".claude/agents"), identity(agents.parent), None, (initial_asset,)),
                Write(PurePosixPath(LOCKFILE_NAME), project.identity.root, None, encode_lockfile((pin,))),
            ), [".claude/agents", LOCKFILE_NAME], purpose="asset_transfer")
            self.assertEqual((agents / initial_asset.name).read_bytes(), initial_asset.content)

            # A staged lockfile and already-published asset must remain in place.
            asset_path = PurePosixPath(".claude/agents/demo.md")
            def fail_lockfile(target):
                if target.name == LOCKFILE_NAME:
                    raise OSError("fixture interruption before the lockfile rename")

            with self.assertRaises(MutationError):
                publisher.apply((
                    Write(asset_path, identity(agents), None, b"fixture asset"),
                    Write(PurePosixPath(LOCKFILE_NAME), project.identity.root, stamp(lockfile), encode_lockfile(())),
                ), purpose="asset_transfer", before_publish=fail_lockfile)
            (transaction_id,) = publisher.pending()
            transaction = tx_root / transaction_id.hex
            confirmation = f"{path}/{transaction_id}/confirm"
            inventory_status, _, inventory = await request("GET", f"/api/projects/{project.id}/inventory/claude/agents")
            self.assertEqual(inventory_status, 200, inventory)
            self.assertTrue(json.loads(inventory)["recoveryRequired"])
            (entry,) = json.loads((await request("GET", path))[2])["transactions"]
            self.assertEqual((entry["status"], entry["purpose"]), ("manual", "asset_transfer"))
            self.assertIn("still staged", entry["guidance"])
            tracked = (root, transaction)
            before = [file_snapshot(directory) for directory in tracked]
            self.assertEqual((await request("POST", confirmation, {"confirmed": True}))[0], 409)
            self.assertEqual([file_snapshot(directory) for directory in tracked], before)

            # Changed live bytes and a damaged intent each keep the recovery block.
            (root / asset_path).write_bytes(b"externally edited")
            (entry,) = json.loads((await request("GET", path))[2])["transactions"]
            self.assertIn("no longer match", entry["guidance"])
            intent = next(transaction.glob("intent-*"))
            intent.write_bytes(intent.read_bytes() + b" ")
            (entry,) = json.loads((await request("GET", path))[2])["transactions"]
            self.assertEqual((entry["purpose"], entry["status"], entry["relativePaths"]), ("unknown", "manual", []))
            before = [file_snapshot(directory) for directory in tracked]
            self.assertEqual((await request("POST", confirmation, {"confirmed": True}))[0], 409)
            self.assertEqual([file_snapshot(directory) for directory in tracked], before)
