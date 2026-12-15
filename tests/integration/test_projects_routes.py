from __future__ import annotations

import json
import os
import sys
import unittest
from dataclasses import replace
from hashlib import sha256
from pathlib import Path, PurePosixPath
from unittest.mock import patch
from uuid import UUID, uuid4

from harness_asset_manager.application.hooks.store import HookSpec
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
from harness_asset_manager.application.projects.registry import (
    FileIdentity,
    Project,
    registry_path,
)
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
            self.assertEqual(
                {(t["harness"], t["family"], t["pathTemplate"]) for t in listing["observedTargets"]},
                {("claude", "mcp", ".mcp.json"), ("claude", "hooks", ".claude/settings.json"),
                 ("codex", "mcp", ".codex/config.toml"), ("codex", "hooks", ".codex/config.toml"),
                 ("codex", "hooks", ".codex/hooks.json")},
            )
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

    async def test_verify_device_change_preserves_registration_and_guards_recovery(self) -> None:
        original_from_stat = FileIdentity.from_stat

        def with_birth_time(info: os.stat_result) -> FileIdentity:
            observed = original_from_stat(info)
            return replace(observed, birth_ns=1) if observed.birth_ns is None else observed

        with (
            AppTestHarness(api_token="fixture-token") as harness,
            patch.object(FileIdentity, "from_stat", side_effect=with_birth_time),
        ):
            app = harness.server.server.config.app
            root = (harness.spec.home / "checkout").resolve()
            root.mkdir()
            git(root, "init", "-q")
            registry = harness.container.projects
            project, _ = registry.register(str(root), "Fixture", ("claude",))
            paths = harness.container.paths
            saved = registry_path(paths.state_dir, paths.data_dir, paths.default_data_dir)
            assert saved is not None
            storage = PublicationStorage(saved.parent)
            publisher = storage.journal_for(project.id, root, project.identity.root)
            completed_id = publisher.apply((Write(PurePosixPath("example.txt"), project.identity.root, None, b"example"),))
            scope = saved.parent / "project-publication" / project.id.hex
            archive = scope / completed_id.hex
            (intent_path,) = archive.glob("intent-*")
            intent = json.loads(intent_path.read_bytes())
            for key in ("root", "storage", "transaction"):
                intent[key]["device"] -= 1
            intent_bytes = json.dumps(intent).encode()
            intent_path.unlink()
            (archive / f"intent-{sha256(intent_bytes).hexdigest()}").write_bytes(intent_bytes)
            archive_before = file_snapshot(archive)
            self.assertEqual(storage.pending(uuid4(), root, replace(project.identity.root, device=-1)), ())
            payload = json.loads(saved.read_text())
            for entry in payload["projects"][0]["identity"].values():
                entry["device"] -= 1
            saved.write_text(json.dumps(payload))
            before = saved.read_bytes()
            detail = f"/api/projects/{project.id}"

            async def request(method: str, path: str, body: dict | None = None):
                return await asgi_request(
                    app, method, path, headers={"Host": "localhost", "Content-Type": "application/json"},
                    body=json.dumps(body) if body is not None else None,
                )

            listing = await request("GET", "/api/projects")
            observed = json.loads(listing[2])["projects"][0]
            self.assertEqual(observed["rootStatus"], "device_changed")
            self.assertIn("Verify the checkout", (await request("GET", detail + "/recovery"))[2])
            self.assertEqual((await request("POST", detail + "/relink", {"root": str(root)}))[0], 409)
            self.assertEqual(saved.read_bytes(), before)

            retained = scope / uuid4().hex
            retained.mkdir(mode=0o700)
            verification = {"root": str(root), "deviceChangeReview": observed["deviceChangeReview"]}
            stale = await request("POST", detail + "/relink", {**verification, "deviceChangeReview": "0" * 64})
            self.assertEqual(stale[0], 409)
            self.assertEqual(json.loads(stale[2])["code"], "stale_preview")
            recovery = json.loads((await request("GET", detail + "/recovery"))[2])
            self.assertEqual(recovery["transactions"][0]["transactionId"], str(UUID(hex=retained.name)))
            self.assertEqual(recovery["transactions"][0]["status"], "manual")
            blocked = await request("POST", detail + "/relink", verification)
            self.assertEqual((blocked[0], json.loads(blocked[2])["code"]), (409, "recovery_required"))
            self.assertTrue(retained.is_dir())
            self.assertEqual(saved.read_bytes(), before)
            retained.rmdir()

            verified = await request("POST", detail + "/relink", verification)
            self.assertEqual(verified[0], 200, verified[2])
            self.assertEqual(json.loads(verified[2]), {
                "id": str(project.id), "root": str(root), "name": "Fixture", "enabledHarnesses": ["claude"],
                "rootStatus": "available", "locationRevision": 1, "deviceChangeReview": None,
            })
            self.assertEqual(registry.get(project.id).identity, project.identity)
            self.assertEqual(publisher.pending(), ())
            self.assertEqual(file_snapshot(archive), archive_before)

            root.rename(root.with_name("original"))
            root.mkdir()
            git(root, "init", "-q")
            listing = await request("GET", "/api/projects")
            self.assertEqual(json.loads(listing[2])["projects"][0]["rootStatus"], "replaced")
            self.assertEqual((await request("POST", detail + "/relink", verification))[0], 409)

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

    async def test_observed_inventory_is_scoped_read_only_and_sanitized(self) -> None:
        with AppTestHarness(api_token="fixture-token") as harness:
            app = harness.server.server.config.app
            root, other = (harness.spec.home / name for name in ("checkout", "other-checkout"))
            for path in (root, other):
                path.mkdir()
                git(path, "init", "-q")
            registry = harness.container.projects
            project, _ = registry.register(str(root), "Fixture", ("claude", "codex"))
            other_project, _ = registry.register(str(other), "Other", ("claude",))
            (root / ".claude").mkdir()
            (root / ".codex").mkdir()
            (root / ".mcp.json").write_text(json.dumps({"mcpServers": {
                "Mixed_Name": {"command": "mcp-private-command", "env": {"SECRET": "mcp-private-env"}},
                "mixed-name": {"url": "https://example.invalid/private", "headers": {"X-Key": "mcp-private-header"}},
            }}))
            (other / ".mcp.json").write_text('{"mcpServers":{"other-only":{"command":"other"}}}')
            store = harness.container.hooks_store
            for spec in (
                HookSpec("known-user", "pre_tool_use", "hook-private-known", "shell"),
                HookSpec("ambiguous-one", "pre_tool_use", "hook-private-ambiguous", "shell"),
                HookSpec("ambiguous-two", "pre_tool_use", "hook-private-ambiguous", "shell"),
            ):
                store.upsert_managed(spec)
            (root / ".claude/settings.json").write_text(json.dumps({"hooks": {"PreToolUse": [
                {"matcher": "Bash", "hooks": [
                    {"type": "command", "command": "hook-private-known"},
                    {"type": "command", "command": "hook-private-ambiguous"},
                    {"type": "command", "command": "hook-private-ambiguous"},
                    {"type": "command", "command": "hook-private-other", "id": "known-user"},
                ]},
                {"matcher": "private-matcher", "hooks": [{"type": "command", "command": "hook-private-ambiguous"}]},
            ]}}))
            (root / ".claude/settings.local.json").write_text('not valid: the local layer must not be read')
            (root / ".codex/config.toml").write_text(
                '[mcp_servers."Mixed_Name"]\ncommand="codex-private-command"\n'
                '[[hooks.Stop]]\n[[hooks.Stop.hooks]]\ntype="command"\ncommand="codex-private-stop"\n'
                '[[hooks.Stop.hooks]]\ntype="command"\ncommand="codex-private-other-stop"\n'
            )
            (root / ".codex/hooks.json").write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
                {"type": "command", "command": "codex-private-stop"},
            ]}], "SessionStart": [{"hooks": [{"type": "command", "command": "codex-private-start"}]}]}}))
            observed_paths = (root, other, harness.container.paths.data_dir)
            before = [file_snapshot(path) for path in observed_paths]
            base = f"/api/projects/{project.id}"

            async def get(url: str, expected: int = 200) -> dict:
                status, _, body = await asgi_request(app, "GET", url, headers={"Host": "localhost"})
                self.assertEqual(status, expected, body)
                for private in ("mcp-private", "hook-private", "codex-private", "private-matcher", "example.invalid"):
                    self.assertNotIn(private, body)
                return json.loads(body)

            mcp = await get(f"{base}/inventory/claude/mcp")
            self.assertEqual(mcp, {
                "scope": {"kind": "project", "projectId": str(project.id)}, "harness": "claude", "family": "mcp",
                "items": [{"id": name, "name": name, "relativePath": ".mcp.json"} for name in ("Mixed_Name", "mixed-name")],
                "recoveryRequired": False, "issues": [],
            })
            other_mcp = await get(f"/api/projects/{other_project.id}/inventory/claude/mcp")
            self.assertEqual(other_mcp["scope"]["projectId"], str(other_project.id))
            self.assertEqual([item["id"] for item in other_mcp["items"]], ["other-only"])
            await get(f"/api/projects/{other_project.id}/inventory/codex/mcp", 422)
            await get(f"/api/projects/{uuid4()}/inventory/claude/mcp", 404)
            await get(f"{base}/edit/claude/hooks/known-user", 422)
            hooks = await get(f"{base}/inventory/claude/hooks")
            self.assertEqual(hooks["issues"], [])
            self.assertEqual(len(hooks["items"]), 4)
            self.assertIn({"id": "known-user", "name": "known-user", "relativePath": ".claude/settings.json"}, hooks["items"])
            opaque = [item for item in hooks["items"] if item["id"].startswith("project-hook:")]
            self.assertEqual({item["name"] for item in opaque}, {f"PreToolUse · {i}" for i in range(1, 4)})
            self.assertEqual(len({item["id"] for item in opaque}), 3)
            self.assertEqual((await get(f"{base}/inventory/codex/mcp"))["items"][0]["id"], "Mixed_Name")
            codex_hooks = await get(f"{base}/inventory/codex/hooks")
            by_name = {item["name"]: item for item in codex_hooks["items"]}
            self.assertEqual(len(codex_hooks["items"]), 3)
            self.assertEqual(set(by_name), {"Stop · 1", "Stop · 2", "SessionStart · 1"})
            self.assertEqual(by_name["Stop · 1"]["relativePath"], ".codex/hooks.json")
            self.assertEqual(by_name["Stop · 2"]["relativePath"], ".codex/config.toml")
            (root / ".codex/hooks.json").rename(root / ".codex/hooks.disabled.json")
            inline = await get(f"{base}/inventory/codex/hooks")
            self.assertCountEqual(inline["items"], [
                {**by_name["Stop · 1"], "relativePath": ".codex/config.toml"}, by_name["Stop · 2"],
            ])
            (root / ".codex/hooks.disabled.json").rename(root / ".codex/hooks.json")
            remote = await asgi_request(
                app, "GET", f"{base}/inventory/claude/hooks", client=("192.0.2.10", 50000),
                headers={"Host": "localhost", "Authorization": "Bearer fixture-token"},
            )
            self.assertEqual(remote[0], 403)
            self.assertEqual([file_snapshot(path) for path in observed_paths], before)

    async def test_observed_inventory_reports_bad_unsafe_and_oversized_files_without_values(self) -> None:
        with AppTestHarness() as harness:
            root = harness.spec.home / "checkout"
            root.mkdir()
            git(root, "init", "-q")
            project, _ = harness.container.projects.register(str(root), "Fixture", ("claude", "codex"))
            outside = harness.spec.home / "outside"
            outside.mkdir()
            (outside / "settings.json").write_text('{"hooks":{"Stop":[{"hooks":[{"type":"command","command":"secret"}]}]}}')
            (root / ".claude").symlink_to(outside, target_is_directory=True)
            (root / ".codex").mkdir()
            (root / ".codex/config.toml").write_text("#" * (1024 * 1024 + 1))
            (root / ".mcp.json").write_text('{"mcpServers":{"outside-secret": well}}')
            app = harness.server.server.config.app
            for suffix, path in (("claude/hooks", ".claude/settings.json"), ("claude/mcp", ".mcp.json"),
                                 ("codex/mcp", ".codex/config.toml")):
                status, _, body = await asgi_request(
                    app, "GET", f"/api/projects/{project.id}/inventory/{suffix}", headers={"Host": "localhost"},
                )
                self.assertEqual(status, 200, body)
                self.assertNotIn("secret", body)
                result = json.loads(body)
                self.assertEqual(result["items"], [])
                self.assertEqual([issue["relativePath"] for issue in result["issues"]], [path])
                self.assertFalse(result["recoveryRequired"])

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
