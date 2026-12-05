from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from harness_asset_manager.api.app import create_app
from harness_asset_manager.application import build_backend_container
from harness_asset_manager.application.mcp.store import McpServerSpec, McpSource
from harness_asset_manager.application.projects import filesystem
from harness_asset_manager.application.projects.filesystem import (
    JournaledPublisher,
    _NativePublisher,
)
from harness_asset_manager.application.projects.lockfile import (
    LOCKFILE_NAME,
    InstallPin,
    encode_lockfile,
)
from harness_asset_manager.application.projects.registry import registry_path
from harness_asset_manager.application.skills.marketplace import MarketplaceCatalog
from harness_asset_manager.store_config import save_configured_store_dir
from tests.integration.test_api_token import asgi_request
from tests.support.fake_home import create_fake_home_spec, seed_skill_package
from tests.unit.test_project_registry import file_snapshot, git

_SKILL = b"---\nname: demo\ndescription: Demo skill\n---\nProject skill\n"
_AGENT = b"---\nname: Demo\ndescription: Demo agent\nskills: [demo]\n---\nProject agent\n"
_COMMAND = b"---\ndescription: Demo command\n---\nProject command\n"
_write = filesystem._write


def _fail_complete(fd, name, content, mode=0o600):
    if name == "complete":
        raise OSError("fixture interruption after publication")
    _write(fd, name, content, mode)


def _put(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _tree(root: Path) -> dict[str, tuple[int, object]]:
    result: dict[str, tuple[int, object]] = {}
    for path in root.rglob("*"):
        info = path.lstat()
        content = os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None
        result[str(path.relative_to(root))] = (info.st_mode, content)
    return result


class _ProjectRoutesFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.spec = create_fake_home_spec(root)
        self.container = build_backend_container(
            self.spec.env(), marketplace_catalog=MarketplaceCatalog(warm_on_init=False),
        )
        self.app = self.make_app()

    def make_app(self, *, transfers=False, preferences=False):
        return create_app(
            self.container, allow_remote=True, api_token="fixture-token",
            enable_project_transfers=transfers, enable_project_preference_copies=preferences,
        )

    async def request(self, path: str, body=None, *, method="GET", status=200, headers=None, client=("127.0.0.1", 1)):
        code, _, raw = await asgi_request(
            self.app, method, path, body=json.dumps(body) if body is not None else None,
            headers={"Host": "localhost", "Content-Type": "application/json", **(headers or {})}, client=client,
        )
        self.assertEqual(code, status, raw)
        return json.loads(raw) if raw else None

    async def checkout(self, name: str):
        root = self.spec.home / name
        root.mkdir()
        git(root, "init", "-q")
        record = await self.request(
            "/api/projects", {"root": str(root), "name": name, "enabledHarnesses": ["claude", "codex"]},
            method="POST", status=201,
        )
        return root, record["id"], record.get("locationRevision", 0)


class ProjectReadBoundaryTests(_ProjectRoutesFixture):
    async def test_agent_options_snapshots_do_not_adopt_mcp_or_rebuild_a_stale_store(self) -> None:
        mcp_path = "/api/mcp/servers"
        hermes_path = "/api/agents/hermes-options"
        _, project, _ = await self.checkout("project")
        config = b'{"mcpServers":{"fixture-unmanaged":{"command":"uvx","args":["fixture-mcp"]}}}'
        _put(self.spec.home / ".claude.json", config)
        _put(self.spec.home / ".cursor/mcp.json", config)
        _put(self.spec.hermes_config_path, b"model:\n  provider: fixture-provider\n  default: fixture/model\n")
        await self.request("/api/settings/auto-adopt/mcp", {"enabled": True}, method="PUT")
        self.container.mcp_store.upsert_managed(McpServerSpec(
            name="fixture-managed", display_name="Managed fixture", source=McpSource.marketplace("fixture/managed"),
            transport="stdio", command="uvx", args=("fixture-managed",),
        ))
        self.container.asset_tags.set_tags("mcp", "fixture-managed", ["fixture-tag"])
        before = _tree(self.spec.root)

        await self.request(f"/api/projects/{project}/inventory/claude/agents")
        with patch.object(self.container.mcp_queries, "_marketplace_install_detail") as registry_lookup:
            mcp = await self.request(f"{mcp_path}?snapshot=true")
            self.assertIn("fixture-tag", (await self.request("/api/asset-tags/?snapshot=true"))["tags"])
            registry_lookup.assert_not_called()
        self.assertEqual({entry["name"]: entry["kind"] for entry in mcp["entries"]}, {
            "fixture-managed": "managed", "fixture-unmanaged": "unmanaged",
        })
        self.assertEqual(await self.request(f"{hermes_path}?snapshot=true"), {
            "providers": [{"id": "fixture-provider", "models": ["fixture/model"]}],
        })
        self.assertEqual(_tree(self.spec.root), before)

        self.assertNotIn(self.container.paths.store_source, {"state_dir", "env"})
        new_store = self.spec.root / "relocated"
        _put(new_store / "sentinel", b"existing destination file")
        save_configured_store_dir(self.container.paths.store_config_path, new_store, home=self.spec.home)
        after_pointer_change = _tree(self.spec.root)
        for path in (mcp_path, hermes_path):
            with self.subTest(path=path):
                self.assertEqual((await self.request(f"{path}?snapshot=true", status=409))["code"], "stale_preview")
                self.assertIs(self.app.state.container, self.container)
                self.assertEqual(_tree(self.spec.root), after_pointer_change)

    async def test_combined_reads_preserve_store_harness_checkout_and_journal_bytes(self) -> None:
        self.app = self.make_app(transfers=True, preferences=True)
        root, project, _ = await self.checkout("project")
        seed_skill_package(self.spec.claude_root, "demo", "demo", body="User skill")
        _put(self.spec.home / ".claude/agents/demo.md", _AGENT.replace(b"Project agent", b"User agent"))
        _put(self.spec.home / ".claude/commands/demo.md", _COMMAND.replace(b"Project command", b"User command"))
        _put(self.spec.home / ".claude/settings.json", b'{"spinnerTipsEnabled":true}\n')
        _put(root / ".claude/skills/demo/SKILL.md", _SKILL)
        _put(root / ".claude/agents/demo.md", _AGENT)
        _put(root / ".claude/commands/other.md", _COMMAND)
        _put(root / ".claude/settings.json", b'{"showTurnDuration":false,"env":{"FIELD":"fixture"}}\n')
        await self.request("/api/agents", {
            "name": "Tracked", "description": "Tracked User agent", "prompt": "stored prompt",
        }, method="POST")
        await self.request("/api/agents/tracked/enable", {"harness": "claude"}, method="POST")
        tracked = self.spec.home / ".claude/agents/tracked.md"
        self.assertTrue(tracked.is_symlink())
        tracked.unlink()
        tracked.write_bytes(_AGENT.replace(b"Project agent", b"Edited User binding"))
        await self.request("/api/slash-commands", {
            "name": "baseline", "description": "Managed command", "prompt": "Canonical command.",
        }, method="POST")
        for family in ("skills", "agents", "slash_commands"):
            await self.request(f"/api/settings/auto-adopt/{family}", {"enabled": True}, method="PUT")
        await self.request("/api/configs/claude/enable", method="POST")

        before = _tree(self.spec.root)
        skill_rows, agent_rows, command_rows = await asyncio.gather(
            self.request("/api/skills?snapshot=true"), self.request("/api/agents?snapshot=true"),
            self.request("/api/slash-commands?snapshot=true"),
        )
        skill = next(row for row in skill_rows["rows"] if row["name"] == "demo")
        self.assertEqual(skill["displayStatus"], "Unmanaged")
        self.assertIn("User skill", str(await self.request(f"/api/skills/{skill['skillRef']}?snapshot=true")))
        agent = next(row for row in agent_rows["entries"] if row["ref"] == "claude/demo")
        self.assertIn("User agent", str(await self.request(f"/api/agents/{agent['ref']}?snapshot=true")))
        self.assertEqual([item["name"] for item in command_rows["commands"]], ["baseline"])
        self.assertIn("Canonical command.", str(await self.request("/api/slash-commands/baseline?snapshot=true")))
        self.assertIn("stored prompt", str(await self.request("/api/agents/tracked?snapshot=true")))
        self.assertTrue(command_rows["reviewCommands"])
        await self.request("/api/slash-commands/demo?snapshot=true", status=404)
        await self.request(f"/api/skills/{skill['skillRef']}/source-status?snapshot=true")
        configs = await self.request("/api/configs/?snapshot=true")
        self.assertEqual(configs["claude"]["preferences"], {"spinnerTipsEnabled": True})
        await self.request("/api/configs/claude/diff?snapshot=true")
        settings = await self.request("/api/settings?snapshot=true")
        self.assertEqual(settings["storage"]["storeDir"], str(self.container.paths.data_dir))
        self.assertIn("tags", await self.request("/api/asset-tags/?snapshot=true"))
        self.assertEqual((await self.request("/api/health?snapshot=true"))["homeDir"], str(self.spec.home))

        route = f"/api/projects/{project}"
        await self.request("/api/projects")
        for family, slug in (("skills", "demo"), ("agents", "demo"), ("slash_commands", "other")):
            await self.request(f"{route}/inventory/claude/{family}")
            await self.request(f"{route}/user-sources/claude/{family}")
            edited = await self.request(f"{route}/edit/claude/{family}/{slug}")
            self.assertEqual(edited["locator"]["scope"]["projectId"], project)
        await self.request(f"{route}/inventory/claude/configs")
        self.assertEqual(
            (await self.request(f"{route}/edit/claude/configs"))["values"], {"showTurnDuration": False},
        )
        self.assertEqual(_tree(self.spec.root), before)

        # The default APIs still reconcile these same files, with auto-adopt enabled.
        regular_commands = await self.request("/api/slash-commands")
        self.assertEqual([item["name"] for item in regular_commands["commands"]], ["baseline", "demo"])
        regular_skills = await self.request("/api/skills?snapshot=false")
        self.assertTrue(any(item["displayStatus"] == "Managed" for item in regular_skills["rows"]))
        await self.request("/api/agents")
        self.assertTrue(tracked.is_symlink())
        self.assertIn(b"Edited User binding", (self.spec.agents_root / "tracked.md").read_bytes())

    async def test_user_snapshot_refuses_to_rebuild_on_out_of_band_store_change(self) -> None:
        self.assertNotIn(self.container.paths.store_source, {"state_dir", "env"})
        new_store = self.spec.home / "fixture-new-location"
        new_store.mkdir()
        save_configured_store_dir(self.container.paths.store_config_path, new_store, home=self.spec.home)
        before = _tree(self.spec.root)
        for route in ("/api/skills", "/api/settings", "/api/asset-tags/", "/api/health"):
            with self.subTest(route=route):
                info = await self.request(f"{route}?snapshot=true", status=409)
                self.assertEqual(info["code"], "stale_preview")
                self.assertIs(self.app.state.container, self.container)
                self.assertEqual(_tree(self.spec.root), before)
        settings = await self.request("/api/settings")
        self.assertEqual(settings["storage"]["storeDir"], str(new_store))
        self.assertIsNot(self.app.state.container, self.container)

    async def test_project_browsing_refuses_a_stale_user_store_without_rebuilding(self) -> None:
        self.app = self.make_app(transfers=True, preferences=True)
        _, project, _ = await self.checkout("project")
        route = f"/api/projects/{project}"
        paths = ("/api/projects", f"{route}/inventory/claude/skills", f"{route}/user-sources/claude/skills")
        new_store = self.spec.home / "relocated"
        for path in paths:
            await self.request(path)
        await self.request(paths[-1], status=403, headers={"Authorization": "Bearer fixture-token"},
                           client=("192.0.2.1", 1))
        _put(self.container.paths.store_config_path, json.dumps({"storeDir": str(new_store)}).encode())
        before = _tree(self.spec.root)
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual((await self.request(path, status=409))["code"], "stale_preview")
        self.assertEqual(_tree(self.spec.root), before)
        self.assertFalse(new_store.exists())
        self.assertIs(self.app.state.container, self.container)

    async def test_project_browsing_rechecks_the_user_store_before_responding(self) -> None:
        self.app = self.make_app(transfers=True)
        _, project, _ = await self.checkout("project")
        provider = self.app.state.get_project_transfers
        new_store = self.spec.home / "relocated"
        pointer = self.container.paths.store_config_path
        after_pointer_change = {}

        def switch_store(container):
            self.assertIs(container, self.container)
            _put(pointer, json.dumps({"storeDir": str(new_store)}).encode())
            after_pointer_change.update(_tree(self.spec.root))
            return provider(container)

        with patch.object(self.app.state, "get_project_transfers", side_effect=switch_store):
            response = await self.request(f"/api/projects/{project}/user-sources/claude/skills", status=409)
        self.assertEqual(response["code"], "stale_preview")
        self.assertEqual(_tree(self.spec.root), after_pointer_change)
        self.assertIs(self.app.state.container, self.container)


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires native guarded publication")
class ProjectEditRoutesTests(_ProjectRoutesFixture):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.app = self.make_app(transfers=True, preferences=True)
        self.a, self.a_id, self.generation = await self.checkout("a")
        self.b, self.b_id, _ = await self.checkout("b")

    def route(self, target, *, project=None) -> str:
        return f"/api/projects/{project or self.a_id}/edit/{target}"

    async def save(self, target, content, expected, *, status=200, project=None, **extra):
        return await self.request(
            self.route(target, project=project),
            {"content": content, "expectedDigest": expected, **extra}, method="PUT", status=status,
        )

    def retained_transaction(self, entry) -> Path:
        paths = self.container.paths
        registry = registry_path(paths.state_dir, paths.data_dir, paths.default_data_dir)
        assert registry is not None
        return registry.parent / entry["retainedPath"]

    async def test_recovery_confirms_only_matching_live_and_retained_edit(self) -> None:
        for case in ("unchanged", "live", "retained", "spelling"):
            with self.subTest(case=case):
                root, project, _ = await self.checkout(f"recovery-{case}")
                target = "claude/skills/demo"
                primary = ".claude/skills/demo/SKILL.md"
                live = _put(root / primary, _SKILL)
                original = live.stat().st_ino
                a = await self.request(self.route(target, project=project))
                updated = _SKILL + b"Updated.\n"
                with patch.object(filesystem, "_write", side_effect=_fail_complete):
                    error = await self.save(target, updated.decode(), a["digest"], project=project, status=409)
                self.assertEqual(error["code"], "recovery_required")
                recovery = f"/api/projects/{project}/recovery"
                (entry,) = (await self.request(recovery))["transactions"]
                self.assertEqual((entry["purpose"], entry["status"], entry["relativePaths"]),
                                 ("project_asset_edit", "confirmable", [primary]))
                transaction = self.retained_transaction(entry)
                retained = transaction / "0"
                self.assertEqual(live.read_bytes(), updated)
                self.assertEqual(retained.read_bytes(), _SKILL)
                self.assertEqual(retained.stat().st_ino, original)
                confirm = f"{recovery}/{entry['transactionId']}/confirm"
                if case != "unchanged":
                    # An outside edit after GET must be discovered afresh by POST.
                    if case == "spelling":
                        moved = live.rename(live.with_name("temp.md"))
                        moved.rename(live.with_name("skill.md"))
                    else:
                        (live if case == "live" else retained).write_bytes(b"outside bytes")
                    before = (_tree(root), _tree(transaction))
                    with patch.object(filesystem, "_NativeRename", side_effect=AssertionError("replayed edit")):
                        await self.request(confirm, {"confirmed": True}, method="POST", status=409)
                    (changed,) = (await self.request(recovery))["transactions"]
                    self.assertEqual((changed["purpose"], changed["status"]), ("project_asset_edit", "manual"))
                    self.assertEqual((_tree(root), _tree(transaction)), before)
                    continue

                before = (_tree(root), file_snapshot(transaction), live.stat().st_ino)
                with patch.object(filesystem, "_NativeRename", side_effect=AssertionError("replayed edit")):
                    for _ in range(2):
                        await self.request(confirm, {"confirmed": True}, method="POST", status=204)
                self.assertEqual((await self.request(recovery))["transactions"], [])
                self.assertEqual((_tree(root), file_snapshot(transaction), live.stat().st_ino),
                                 (before[0], {**before[1], "complete": b""}, before[2]))
                self.assertEqual(retained.stat().st_ino, original)

    async def test_recovery_of_missing_parent_create_requires_published_subtree(self) -> None:
        rename = filesystem._NativeRename.__call__

        def fail_publication(native, src, source, dst, target, *, exchange):
            if target == ".agents":
                raise OSError("fixture interruption before publication")
            rename(native, src, source, dst, target, exchange=exchange)

        for project, root, published in ((self.a_id, self.a, True), (self.b_id, self.b, False)):
            fault = (
                patch.object(filesystem, "_write", side_effect=_fail_complete) if published else
                patch.object(filesystem._NativeRename, "__call__", fail_publication)
            )
            with fault:
                error = await self.save("codex/skills/demo", _SKILL.decode(), None,
                                        project=project, expectedLocationRevision=self.generation, status=409)
            self.assertEqual(error["code"], "recovery_required")
            recovery = f"/api/projects/{project}/recovery"
            (entry,) = (await self.request(recovery))["transactions"]
            self.assertEqual(entry["relativePaths"], [".agents/skills/demo/SKILL.md"])
            self.assertEqual(entry["status"], "confirmable" if published else "manual")
            live = root / entry["relativePaths"][0]
            tx = self.retained_transaction(entry)
            confirm = f"{recovery}/{entry['transactionId']}/confirm"
            before = (_tree(root), file_snapshot(tx))
            await self.request(confirm, {"confirmed": True}, method="POST", status=204 if published else 409)
            self.assertEqual(_tree(root), before[0])
            if published:
                self.assertEqual(live.read_bytes(), _SKILL)
                self.assertEqual(file_snapshot(tx), {**before[1], "complete": b""})
                self.assertFalse((tx / "0").exists())
            else:
                self.assertFalse((root / ".agents").exists())
                self.assertEqual((tx / "0/skills/demo/SKILL.md").read_bytes(), _SKILL)
                self.assertEqual(file_snapshot(tx), before[1])

    async def test_recovery_rejects_ancestor_that_does_not_compose_declared_primary(self) -> None:
        with patch.object(filesystem, "_write", side_effect=_fail_complete):
            await self.save("codex/skills/demo", _SKILL.decode(), None, expectedLocationRevision=self.generation,
                            status=409)
        recovery = f"/api/projects/{self.a_id}/recovery"
        (entry,) = (await self.request(recovery))["transactions"]
        self.assertEqual(entry["status"], "confirmable")
        tx = self.retained_transaction(entry)
        intent, = tx.glob("intent-*")
        data = json.loads(intent.read_bytes())
        data["logical_paths"] = [".agents/skills/other/SKILL.md"]
        payload = json.dumps(data).encode()
        intent.write_bytes(payload)
        intent.rename(tx / f"intent-{hashlib.sha256(payload).hexdigest()}")

        before = (_tree(self.a), _tree(tx))
        (changed,) = (await self.request(recovery))["transactions"]
        self.assertEqual(changed["status"], "manual")
        await self.request(f"{recovery}/{entry['transactionId']}/confirm", {"confirmed": True}, method="POST", status=409)
        self.assertEqual((_tree(self.a), _tree(tx)), before)

    async def test_skill_edit_is_scoped_and_preserves_package_bytes_modes_and_pin(self) -> None:
        relative = ".claude/skills/demo/SKILL.md"
        a_doc = _put(self.a / relative, _SKILL)
        _put(self.b / relative, _SKILL)
        seed_skill_package(self.spec.claude_root, "demo", "demo")
        seed_skill_package(self.spec.skills_store_root, "demo", "demo")
        support = _put(a_doc.parent / "extras/support.bin", b"\x00\xff")
        support.chmod(0o711)
        support.parent.chmod(0o700)
        a_doc.chmod(0o640)
        (a_doc.parent / "empty").mkdir()
        pin = InstallPin("claude", "skills", "demo", uuid4(), "sha256:" + "1" * 64, "sha256:" + "2" * 64)
        pin_bytes = encode_lockfile([pin])
        lock = _put(self.a / LOCKFILE_NAME, pin_bytes)
        target = "claude/skills/demo"

        a = await self.request(self.route(target))
        b = await self.request(self.route(target, project=self.b_id))
        self.assertEqual(a["relativePath"], relative)
        self.assertEqual(a["content"], b["content"])
        self.assertNotEqual(a["digest"], b["digest"])
        err = await self.save(target, "Changed\n", a["digest"], status=409, project=self.b_id)
        self.assertEqual(err["code"], "stale_preview")

        support.write_bytes(b"\x00\xfe")
        self.assertEqual((await self.save(target, "Changed\n", a["digest"], status=409))["code"], "stale_preview")
        a = await self.request(self.route(target))
        support.chmod(0o751)  # Both modes are executable, so a revision digest alone misses this.
        await self.save(target, "Changed\n", a["digest"], status=409)
        a = await self.request(self.route(target))

        user_before = _tree(self.spec.xdg_data_home), _tree(self.spec.home / ".claude")
        b_before = _tree(self.b)
        package_before = _tree(a_doc.parent)
        saved = await self.save(target, _SKILL.decode().replace("Project skill", "Changed"), a["digest"])
        self.assertNotEqual(saved["digest"], a["digest"])
        self.assertEqual(saved, await self.request(self.route(target)))
        package_before["SKILL.md"] = (stat.S_IFREG | 0o640, saved["content"].encode())
        self.assertEqual(_tree(a_doc.parent), package_before)
        self.assertEqual(lock.read_bytes(), pin_bytes)
        self.assertEqual(_tree(self.b), b_before)
        self.assertEqual((_tree(self.spec.xdg_data_home), _tree(self.spec.home / ".claude")), user_before)
        self.assertEqual(await self.save(target, saved["content"], saved["digest"]), saved)

    async def test_create_has_canonical_targets_exclusive_generation_and_no_user_agent_effects(self) -> None:
        asset = "claude/agents/demo"
        await self.request(self.route(asset), status=404)
        await self.save(asset, _AGENT.decode(), None, status=422)
        stale = await self.save(asset, _AGENT.decode(), None, expectedLocationRevision=self.generation + 1, status=409)
        self.assertEqual(stale["code"], "stale_preview")
        user_agent = _put(self.spec.agents_root / "demo.md", _AGENT.replace(b"Project agent", b"User agent"))
        user_before = _tree(self.spec.xdg_data_home), _tree(self.spec.home)
        created = await self.save(asset, _AGENT.decode(), None, expectedLocationRevision=self.generation)
        self.assertEqual(created["relativePath"], ".claude/agents/demo.md")
        await self.save(asset, _AGENT.decode(), None, expectedLocationRevision=self.generation, status=409)

        # Editing project agent metadata must not validate or create User dependencies or bindings.
        update = _AGENT.decode().replace("skills: [demo]", "skills: [missing-skill]\nmcpServers: [project-server]")
        await self.save(asset, update, created["digest"])
        self.assertEqual((self.a / created["relativePath"]).read_text(), update)
        self.assertIn(b"User agent", user_agent.read_bytes())
        self.assertEqual(_tree(self.spec.xdg_data_home), user_before[0])
        user_home_after = {k: v for k, v in _tree(self.spec.home).items() if not k.startswith("a/")}
        self.assertEqual(user_home_after, {k: v for k, v in user_before[1].items() if not k.startswith("a/")})

        for relative, content, path in (
            ("claude/slash_commands/command", _COMMAND, ".claude/commands/command.md"),
            ("codex/skills/demo", _SKILL, ".agents/skills/demo/SKILL.md"),
        ):
            row = await self.save(relative, content.decode(), None, expectedLocationRevision=self.generation)
            self.assertEqual(row["relativePath"], path)
            self.assertEqual((self.a / path).read_bytes(), content)
        self.assertFalse((self.a / LOCKFILE_NAME).exists())
        pin = InstallPin("claude", "agents", "reserved", uuid4(), "sha256:" + "1" * 64, "sha256:" + "2" * 64)
        lockfile = _put(self.a / LOCKFILE_NAME, encode_lockfile([pin]))
        denied = await self.save(
            "claude/agents/reserved", _AGENT.decode(), None, expectedLocationRevision=self.generation, status=409,
        )
        self.assertEqual(denied["code"], "collision")
        self.assertEqual(lockfile.read_bytes(), encode_lockfile([pin]))
        self.assertFalse((self.a / ".claude/agents/reserved.md").exists())

    async def test_unsafe_targets_namespace_git_and_body_refuse_before_writes(self) -> None:
        _put(self.a / ".claude/commands/occupied.md", _COMMAND)
        _put(self.a / ".claude/skills/demo/SKILL.md", _SKILL)
        before = _tree(self.a)
        revision = {"expectedLocationRevision": self.generation}
        await self.save("claude/agents/../outside", _AGENT.decode(), None, status=404, **revision)
        await self.save("claude/agents/a\\b", _AGENT.decode(), None, status=422, **revision)
        await self.save("codex/agents/demo", _AGENT.decode(), None, status=422, **revision)
        await self.save("claude/skills/occupied", _SKILL.decode(), None, status=409, **revision)
        await self.save("claude/skills/other", _SKILL.decode().replace("name: demo", "name: occupied"), None, status=409, **revision)
        await self.save("claude/slash_commands/demo", _COMMAND.decode(), None, status=409, **revision)
        await self.save("claude/agents/invalid", "not an agent", None, status=422, **revision)
        await self.save("claude/agents/oversize", _AGENT.decode() + "é" * 150_000, None, status=422, **revision)
        await self.save("claude/agents/oversize", "x" * 1_600_000, None, status=413, **revision)
        self.assertEqual(_tree(self.a), before)

        _put(self.a / ".claude/agents/Demo.md", _AGENT)
        await self.save("claude/agents/demo", _AGENT.decode(), None, status=409, **revision)
        hidden = _put(self.b / "outside.md", _AGENT)
        (self.a / ".claude/agents/symlink.md").symlink_to(hidden)
        (self.a / ".claude/agents/hardlink.md").hardlink_to(hidden)
        for unsafe in ("symlink", "hardlink"):
            await self.request(self.route(f"claude/agents/{unsafe}"), status=422)
            self.assertEqual(hidden.read_bytes(), _AGENT)
        _put(self.a / ".gitignore", b".claude/agents/ignored.md\n")
        error = await self.save("claude/agents/ignored", _AGENT.decode(), None, status=409, **revision)
        self.assertEqual(error["code"], "git_not_portable")
        self.assertFalse((self.a / ".claude/agents/ignored.md").exists())

    async def test_simultaneous_exclusive_creates_cannot_overwrite(self) -> None:
        target = self.route("claude/agents/demo")
        body = {"expectedDigest": None, "expectedLocationRevision": self.generation}

        async def submit(prompt: str):
            return await asgi_request(
                self.app, "PUT", target,
                headers={"Host": "localhost", "Content-Type": "application/json"},
                body=json.dumps({**body, "content": _AGENT.decode() + prompt}),
            )

        results = await asyncio.gather(submit("first"), submit("second"))
        self.assertEqual(sorted(result[0] for result in results), [200, 409])
        published = json.loads(next(result[2] for result in results if result[0] == 200))
        self.assertEqual((self.a / published["relativePath"]).read_text(), published["content"])
        self.assertEqual(await self.request(target), published)

    async def test_registry_writer_waits_for_publication_while_readers_proceed(self) -> None:
        import fcntl

        target = "claude/agents/demo"
        path = _put(self.a / ".claude/agents/demo.md", _AGENT)
        review = await self.request(self.route(target))
        registry = self.container.projects
        lock_file = registry._lock.stat()
        loop = asyncio.get_running_loop()
        at_publish = asyncio.Event()
        writer_contended = asyncio.Event()
        allow_publish = Event()
        publish = _NativePublisher.publish
        flock = fcntl.flock

        def pause_publish(publisher, **kwargs):
            loop.call_soon_threadsafe(at_publish.set)
            self.assertTrue(allow_publish.wait(10), "Publication was never released.")
            return publish(publisher, **kwargs)

        def observe_flock(fd, operation):
            try:
                flock(fd, operation)
            except BlockingIOError:
                info = os.fstat(fd)
                if operation & fcntl.LOCK_EX and (info.st_dev, info.st_ino) == (lock_file.st_dev, lock_file.st_ino):
                    loop.call_soon_threadsafe(writer_contended.set)
                raise

        def read_with_shared_lock():
            with registry.publication_lock():
                return {str(project.id) for project in registry.list()}

        with patch.object(_NativePublisher, "publish", pause_publish), patch.object(fcntl, "flock", observe_flock):
            saving = asyncio.create_task(self.save(target, _AGENT.decode() + "Updated\n", review["digest"]))
            mutation = None
            try:
                await asyncio.wait_for(at_publish.wait(), 5)
                mutation = asyncio.create_task(self.request(
                    f"/api/projects/{self.a_id}", {"enabledHarnesses": []}, method="PATCH",
                ))
                await asyncio.wait_for(writer_contended.wait(), 3)
                self.assertFalse(mutation.done())
                self.assertEqual(path.read_bytes(), _AGENT)
                listing, inventory, shared_ids = await asyncio.wait_for(asyncio.gather(
                    self.request("/api/projects"),
                    self.request(f"/api/projects/{self.b_id}/inventory/claude/agents"),
                    asyncio.to_thread(read_with_shared_lock),
                ), 3)
                self.assertEqual(shared_ids, {self.a_id, self.b_id})
                self.assertEqual(inventory["items"], [])
                active = next(project for project in listing["projects"] if project["id"] == self.a_id)
                self.assertIn("claude", active["enabledHarnesses"])
                self.assertFalse(mutation.done())
            finally:
                allow_publish.set()
                await asyncio.gather(saving, *([mutation] if mutation is not None else []))
            self.assertEqual(path.read_text(), saving.result()["content"])
            self.assertEqual(mutation.result()["enabledHarnesses"], [])

    async def test_secondary_file_race_during_publication_requires_recovery(self) -> None:
        primary = _put(self.a / ".claude/skills/demo/SKILL.md", _SKILL)
        secondary = _put(primary.parent / "notes.txt", b"before")
        target = "claude/skills/demo"
        review = await self.request(self.route(target))
        publish = JournaledPublisher.apply

        def concurrent_edit(journal, *args, **kwargs):
            secondary.write_bytes(b"racing")
            return publish(journal, *args, **kwargs)

        with patch.object(JournaledPublisher, "apply", concurrent_edit):
            error = await self.save(target, "Updated\n", review["digest"], status=409)
        self.assertEqual(error["code"], "recovery_required")
        self.assertEqual(primary.read_bytes(), _SKILL)
        self.assertEqual(secondary.read_bytes(), b"racing")
        current = await self.request(self.route(target))
        error = await self.save(target, "Updated\n", current["digest"], status=409)
        self.assertEqual(error["code"], "recovery_required")

    async def test_preference_edits_patch_only_selected_bytes_and_preserve_other_scopes(self) -> None:
        original = b'{\r\n "showTurnDuration" : true, "spinnerTipsEnabled": false,\r\n "env":{"LOCAL":"fixture"}\r\n}\r\n'
        path = _put(self.a / ".claude/settings.json", original)
        path.chmod(0o640)
        settings_local = _put(self.a / ".claude/settings.local.json", b'{"showTurnDuration":false}\n')
        _put(self.spec.home / ".claude/settings.json", original)
        _put(self.b / ".claude/settings.json", original)
        preserved = _tree(self.b), _tree(self.spec.home / ".claude"), settings_local.read_bytes()
        route = self.route("claude/configs")
        current = await self.request(route)
        self.assertEqual(current["values"], {"showTurnDuration": True, "spinnerTipsEnabled": False})
        self.assertNotEqual(current["digest"], (await self.request(self.route("claude/configs", project=self.b_id)))["digest"])
        for invalid in ({"spinnerTipsEnabled": 1}, {"env": True}, {"showTurnDuration": "false"}):
            await self.request(route, {"values": invalid, "expectedDigest": current["digest"]}, method="PUT", status=422)

        saved = await self.request(route, {
            "values": {"showTurnDuration": False}, "expectedDigest": current["digest"],
        }, method="PUT")
        self.assertEqual(saved["values"], {"showTurnDuration": False, "spinnerTipsEnabled": False})
        self.assertEqual(path.read_bytes(), original.replace(b" : true", b" : false"))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        self.assertEqual(saved, await self.request(route))
        self.assertEqual((_tree(self.b), _tree(self.spec.home / ".claude"), settings_local.read_bytes()), preserved)
        await self.request(route, {
            "values": {"showTurnDuration": True}, "expectedDigest": current["digest"],
        }, method="PUT", status=409)

    async def test_preference_create_local_boundary_and_independent_opt_ins(self) -> None:
        route = self.route("claude/configs")
        self.assertEqual(await self.request(route), {"values": {}, "digest": None})
        body = {"values": {"spinnerTipsEnabled": True}, "expectedDigest": None}
        await self.request(route, body, method="PUT", status=422)
        await self.request(route, {**body, "expectedLocationRevision": self.generation + 1}, method="PUT", status=409)
        body["expectedLocationRevision"] = self.generation
        self.app = self.make_app(transfers=False, preferences=True)
        await self.save("claude/agents/demo", _AGENT.decode(), None, expectedLocationRevision=self.generation, status=404)
        self.assertEqual((await self.request(route, body, method="PUT"))["values"], body["values"])
        self.assertFalse((self.a / ".claude/settings.local.json").exists())
        self.app = self.make_app(transfers=True, preferences=False)
        await self.request(route, body, method="PUT", status=404)
        await self.request(route)
        for target in ("claude/configs", "claude/agents/demo"):
            for method in ("GET", "PUT"):
                await self.request(self.route(target), method=method, client=("100.64.0.1", 42), status=403)
                await self.request(self.route(target), method=method, headers={"X-Forwarded-For": "127.0.0.1"}, status=403)

    async def test_checkout_replacement_refuses_even_identical_content(self) -> None:
        path = ".claude/agents/demo.md"
        _put(self.a / path, _AGENT)
        review = await self.request(self.route("claude/agents/demo"))
        moved = self.a.with_suffix(".moved")
        self.a.rename(moved)
        self.a.mkdir()
        git(self.a, "init", "-q")
        _put(self.a / path, _AGENT)
        before = file_snapshot(self.a)
        await self.save("claude/agents/demo", _AGENT.decode() + "Changed", review["digest"], status=409)
        self.assertEqual(file_snapshot(self.a), before)
        self.assertEqual((moved / path).read_bytes(), _AGENT)
