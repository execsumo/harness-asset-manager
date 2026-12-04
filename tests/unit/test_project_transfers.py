from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from harness_asset_manager.application.agents.store import AgentStore
from harness_asset_manager.application.mutation_audit import MutationAuditJournal
from harness_asset_manager.application.projects import filesystem
from harness_asset_manager.application.projects.contracts import RevisionFile
from harness_asset_manager.application.projects.discovery import ProjectAssetLocator
from harness_asset_manager.application.projects.filesystem import JournaledPublisher
from harness_asset_manager.application.projects.lockfile import (
    LOCKFILE_NAME,
    decode_lockfile,
)
from harness_asset_manager.application.projects.registry import (
    FileIdentity,
    ProjectRegistry,
)
from harness_asset_manager.application.projects.revisions import RevisionStore
from harness_asset_manager.application.projects.transfers import (
    CanonicalUserSources,
    LocalOriginBindings,
    ProjectTransfers,
    Rendition,
    UserAsset,
    build_project_transfers,
    render_project,
)
from harness_asset_manager.application.skills.store import SkillStore
from harness_asset_manager.application.slash_commands.store import (
    SlashCommandStore,
    SlashCommandStorePaths,
)
from harness_asset_manager.errors import MutationError

_AGENT = b"---\nname: Check\ndescription: Check it\n---\nBody\n"
_SKILL = b"---\nname: verify\ndescription: Verify it\n---\nBody\n"


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires native guarded publication")
class ProjectTransferTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.registry = ProjectRegistry(self.root / "registry.json")
        self.origins = LocalOriginBindings(self.root / "origin-state")
        self.revisions = RevisionStore(self.root / "data")
        self.projects = {}
        self.publishers = {}
        self.user = self.root / "user"
        self.skills = SkillStore(self.user / "skills")
        self.agents = AgentStore(self.user / "agents")
        self.commands = SlashCommandStore(SlashCommandStorePaths(self.user, self.user / "commands"))
        self.reader = CanonicalUserSources(self.skills, self.agents, self.commands)
        self.validations = []
        self.time = 0.0
        self.audit = MutationAuditJournal(self.root / "audit.jsonl")
        self.reject_git = False
        self.renderer = render_project
        self.service = self.make_service()
        self.a = self.checkout("a")
        self.b = self.checkout("b")

    def make_service(self):
        return ProjectTransfers(
            self.registry, self.revisions, self.origins, self.reader.read, self.validate_git,
            lambda project: self.publishers[project.id], render=lambda *args: self.renderer(*args),
            now=lambda: self.time, audit=self.audit,
        )

    def checkout(self, name):
        root = self.root / name
        root.mkdir()
        self.git(root, "init", "-q")
        project, _ = self.registry.register(str(root), name, ("claude", "codex"))
        journal = self.root / f"{name}-recovery"
        journal.mkdir(mode=0o700)
        self.projects[project.id] = root
        self.publishers[project.id] = JournaledPublisher(
            root, project.identity.root, journal, FileIdentity.from_stat(journal.lstat()),
        )
        return project.id

    @staticmethod
    def git(root, *args):
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout

    def validate_git(self, project, asset_path, files):
        self.validations.append((project.id, asset_path, {path: (data, mode) for path, data, mode in files}))
        if self.reject_git:
            raise MutationError("Git policy rejected the transfer.", 422, code="git_policy")
        # Boundary stub supplies the Git stamp. It uses real symbolic HEAD so
        # the branch-switch test exercises unchanged checkout bytes.
        return self.git(project.root, "symbolic-ref", "HEAD")

    @staticmethod
    def write(root, path, content, mode=0o644):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        target.chmod(mode)
        return target

    def loc(self, project, family="agents", slug="check", harness="claude"):
        return ProjectAssetLocator(project, harness, family, slug)

    def agent_source(self):
        path = self.write(self.user, "agents/check.md", _AGENT)
        return path, UserAsset("agents", "check")

    def install(self, target, source):
        selection = self.service.capture(source)
        preview = self.service.preview_install(target, selection.token)
        self.assertIsNotNone(preview.token)
        return self.service.apply(target, preview.token)

    def test_production_bridge_refuses_changed_git_state_and_installs_a_cloneable_pin(self) -> None:
        local = self.root / "private-state"
        local.mkdir(mode=0o700)
        service = build_project_transfers(self.registry, self.root / "data", local, self.reader, self.audit)
        original, source = self.agent_source()
        target = self.loc(self.a)
        checkout = self.projects[self.a]
        live = checkout / ".claude/agents/check.md"
        selection = service.capture(source)
        preview = service.preview_install(target, selection.token)
        assert preview.token is not None
        self.assertFalse((local / "project-publication").exists())
        self.git(checkout, "symbolic-ref", "HEAD", "refs/heads/other")
        with self.fail_code("stale_preview"):
            service.apply(target, preview.token)
        self.assertFalse(live.exists())
        preview = service.preview_install(target, selection.token)
        assert preview.token is not None
        service.apply(target, preview.token)
        self.assertEqual(live.read_bytes(), _AGENT)
        self.assertEqual(original.read_bytes(), _AGENT)
        self.assertEqual(service.pending(target), ())
        self.assertFalse((checkout / ".git/index").exists())
        self.git(checkout, "add", "--", ".claude/agents/check.md", LOCKFILE_NAME)
        self.git(checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-qm", "Pin agent")
        clone = self.root / "clone"
        self.git(checkout, "clone", "-q", str(checkout), str(clone))
        self.assertEqual((clone / ".claude/agents/check.md").read_bytes(), _AGENT)
        self.assertEqual(decode_lockfile((clone / LOCKFILE_NAME).read_bytes()), (preview.pin,))

    @contextmanager
    def fail_code(self, code):
        with self.assertRaises(MutationError) as failure:
            yield
        self.assertEqual(failure.exception.code, code)

    def test_full_package_copy_and_fresh_checkout_managed_provenance(self):
        source = self.projects[self.a]
        self.write(source, ".claude/skills/verify/SKILL.md", _SKILL)
        binary = b"\0\xff\x01"
        self.write(source, ".claude/skills/verify/assets/data.bin", binary)
        self.write(source, ".claude/skills/verify/scripts/run", b"exit 99\n", 0o755)
        src = self.loc(self.a, "skills", "verify")
        dst = self.loc(self.b, "skills", "verify", "codex")
        pinned = self.install(dst, src).pin
        root = self.projects[self.b]
        self.assertEqual((root / ".agents/skills/verify/assets/data.bin").read_bytes(), binary)
        self.assertEqual((root / ".agents/skills/verify/scripts/run").stat().st_mode & 0o777, 0o755)
        lock_bytes = (root / LOCKFILE_NAME).read_bytes()
        self.assertEqual(decode_lockfile(lock_bytes), (pinned,))
        self.assertEqual(set(json.loads(lock_bytes)["installs"][0]), {
            "harness", "family", "slug", "sourceId", "revision", "installedDigest",
        })
        self.assertNotIn(os.fsencode(self.root), lock_bytes)
        self.assertNotIn(str(self.b).encode(), lock_bytes)
        self.assertEqual(self.git(root, "ls-files", "-s"), "")
        self.assertEqual(set(self.validations[-1][2]), {
            PurePosixPath(LOCKFILE_NAME), PurePosixPath(".agents/skills/verify/SKILL.md"),
            PurePosixPath(".agents/skills/verify/assets/data.bin"), PurePosixPath(".agents/skills/verify/scripts/run"),
        })

        self.revisions = RevisionStore(self.root / "empty-cache")
        self.origins = LocalOriginBindings(self.root / "empty-origin-state")
        self.service = self.make_service()
        self.assertEqual(self.service.check_updates(dst).source_status, "unmapped")
        copy = self.install(self.loc(self.a, "skills", "copy"), dst).pin
        self.assertEqual((copy.source_id, copy.revision, copy.installed_digest),
                         (pinned.source_id, pinned.revision, pinned.installed_digest))

    def test_same_project_new_target_then_scope_mismatch_and_repeat(self):
        src = self.loc(self.a)
        self.write(self.projects[self.a], ".claude/agents/check.md", _AGENT)
        selected = self.service.capture(src)
        with self.assertRaises(MutationError):
            self.service.preview_install(src, selected.token)
        with self.assertRaises(MutationError):
            self.service.preview_install(self.loc(self.b, "skills"), selected.token)
        with self.assertRaises(MutationError):
            self.service.preview_install(self.loc(self.b, harness="codex"), selected.token)
        dst = self.loc(self.a, slug="copy")
        preview = self.service.preview_install(dst, selected.token)
        with self.fail_code("stale_preview"):
            self.service.apply(self.loc(self.b, slug="copy"), preview.token)
        self.service.apply(dst, preview.token)
        self.assertFalse((self.projects[self.b] / LOCKFILE_NAME).exists())
        with self.fail_code("stale_preview"):
            self.service.apply(dst, preview.token)
        repeat = self.service.preview_install(dst, selected.token)
        self.assertEqual(repeat.effect, "no_change")
        self.assertIsNone(self.service.apply(dst, repeat.token).transaction_id)

    def test_unmanaged_collision_and_link_preserves_inode(self):
        _, source = self.agent_source()
        root = self.projects[self.a]
        current = self.write(root, ".claude/agents/check.md", _AGENT + b"unrelated secret\n")
        selected = self.service.capture(source)
        target = self.loc(self.a)
        collision = self.service.preview_install(target, selected.token, link_existing=True)
        self.assertEqual(collision.effect, "collision")
        self.assertIsNone(collision.token)
        self.assertEqual(collision.changes[0].path, PurePosixPath(".claude/agents/check.md"))
        self.assertNotIn("secret", repr(collision))
        current.write_bytes(_AGENT)
        before = current.stat()
        collision = self.service.preview_install(target, selected.token)
        self.assertEqual(collision.effect, "collision")
        linked = self.service.preview_install(target, selected.token, link_existing=True)
        self.assertEqual(linked.effect, "link_existing")
        self.service.apply(target, linked.token)
        self.assertEqual(current.stat().st_ino, before.st_ino)
        self.assertEqual(current.read_bytes(), _AGENT)

    def test_origin_observation_reads_mappings_without_reading_sources(self):
        original, source = self.agent_source()
        selected = self.service.capture(source)
        missing = uuid4()
        original.unlink()
        before = self.origins._path.read_bytes()
        self.assertEqual(self.service.observe_origin_mappings([selected.source_id, missing]), {
            selected.source_id: True, missing: False,
        })
        self.assertEqual(self.origins._path.read_bytes(), before)
        self.origins._path.write_text("malformed fixture")
        self.assertEqual(self.service.observe_origin_mappings([selected.source_id, missing]), {
            selected.source_id: None, missing: None,
        })

    def test_project_source_registration_changes_invalidate_selections_and_previews(self):
        src, dst = self.loc(self.a), self.loc(self.b)
        self.write(self.projects[self.a], ".claude/agents/check.md", _AGENT)
        selected = self.service.capture(src)
        preview = self.service.preview_install(dst, selected.token)
        self.registry.update(self.a, "Changed registration", None)
        with self.fail_code("stale_preview"):
            self.service.preview_install(dst, selected.token)
        with self.fail_code("stale_preview"):
            self.service.apply(dst, preview.token)
        self.assertFalse((self.projects[self.b] / LOCKFILE_NAME).exists())

    def test_explicit_update_and_resync_show_both_sides_and_recover_missing(self):
        source, locator = self.agent_source()
        target = self.loc(self.a)
        installed = self.install(target, locator)
        live = self.projects[self.a] / ".claude/agents/check.md"
        live.write_bytes(_AGENT + b"local\n")
        source.write_bytes(_AGENT + b"new version\n")
        check = self.service.check_updates(target)
        self.assertEqual((check.local_status, check.source_status), ("modified", "update_available"))
        collision = self.service.preview_update(target, check.selection.token)
        self.assertEqual(collision.effect, "collision")
        self.assertEqual(len(collision.local_changes), 1)
        self.assertEqual(len(collision.changes), 1)
        explicit = self.service.preview_update(target, check.selection.token, replace_local=True)
        updated = self.service.apply(target, explicit.token)
        self.assertEqual(updated.pin.source_id, installed.pin.source_id)
        self.assertNotEqual(updated.pin.revision, installed.pin.revision)
        self.assertEqual(live.read_bytes(), source.read_bytes())
        pinned = live.read_bytes()
        live.unlink()
        source.unlink()
        check = self.service.check_updates(target)
        self.assertEqual((check.local_status, check.source_status), ("missing", "unavailable"))
        resync = self.service.preview_resync(target)
        self.service.apply(target, resync.token)
        self.assertEqual(live.read_bytes(), pinned)

    def test_exact_rendered_command_resync_after_renderer_upgrade_and_copy_without_source(self):
        self.write(self.user, "commands/check.toml", b'name = "check"\ndescription = "Check"\nprompt = "Run"\n')
        target = self.loc(self.a, "slash_commands")
        result = self.install(target, UserAsset("slash_commands", "check"))
        live = self.projects[self.a] / ".claude/commands/check.md"
        rendered = live.read_bytes()
        self.assertIn(b'description: "Check"', rendered)
        self.assertNotEqual(result.pin.revision, result.pin.installed_digest)
        self.renderer = lambda *_: Rendition("v99", ())
        live.write_bytes(b"local changes")
        resync = self.service.preview_resync(target)
        self.service.apply(target, resync.token)
        self.assertEqual(live.read_bytes(), rendered)
        self.revisions = RevisionStore(self.root / "empty-cache")
        self.service = self.make_service()
        dest = self.loc(self.b, "slash_commands", "copy")
        copy = self.install(dest, target).pin
        self.assertEqual((copy.source_id, copy.revision, copy.installed_digest),
                         (result.pin.source_id, result.pin.revision, result.pin.installed_digest))

    def test_cross_harness_rendition_requires_verified_source_when_installed_bytes_differ(self):
        self.write(self.user, "skills/verify/SKILL.md", _SKILL)

        def render(source, target, files):
            output = (*files, RevisionFile("rendition", target.harness.encode(), False))
            return Rendition("fixture-per-harness", output)

        self.renderer = render
        installed = self.loc(self.a, "skills", "verify")
        pin = self.install(installed, UserAsset("skills", "verify")).pin
        self.assertNotEqual(pin.revision, pin.installed_digest)
        target = self.loc(self.b, "skills", "verify", "codex")
        selected = self.service.capture(installed)
        preview = self.service.preview_install(target, selected.token)
        self.service.apply(target, preview.token)
        path = self.projects[self.b] / ".agents/skills/verify/rendition"
        self.assertEqual(path.read_bytes(), b"codex")

        self.revisions = RevisionStore(self.root / "empty-rendition-cache")
        self.origins = LocalOriginBindings(self.root / "empty-rendition-origins")
        self.service = self.make_service()
        selected = self.service.capture(installed)
        with self.fail_code("source_unavailable"):
            self.service.preview_install(self.loc(self.b, "skills", "copy", "codex"), selected.token)

    def test_missing_revision_and_corrupt_revision_are_distinct(self):
        _, source = self.agent_source()
        target = self.loc(self.a)
        result = self.install(target, source)
        live = self.projects[self.a] / ".claude/agents/check.md"
        obj = self.revisions.root / result.pin.installed_digest.partition(":")[2]
        obj.chmod(0o600)
        obj.write_bytes(b"corrupt")
        with self.fail_code("revision_integrity"):
            self.service.preview_resync(target)
        obj.unlink()
        self.assertEqual(self.service.preview_resync(target).effect, "no_change")
        obj.unlink()
        live.write_bytes(_AGENT + b"local\n")
        with self.fail_code("source_unavailable"):
            self.service.preview_resync(target)

    def test_stale_lockfile_branch_source_and_token_expiration(self):
        path, locator = self.agent_source()
        target = self.loc(self.a)
        root = self.projects[self.a]
        selection = self.service.capture(locator)
        preview = self.service.preview_install(target, selection.token)
        self.write(root, LOCKFILE_NAME, b'{"schemaVersion":1,"installs":[]}\n')
        with self.fail_code("stale_preview"):
            self.service.apply(target, preview.token)
        preview = self.service.preview_install(target, selection.token)
        self.git(root, "symbolic-ref", "HEAD", "refs/heads/switched")
        with self.fail_code("stale_preview"):
            self.service.apply(target, preview.token)
        preview = self.service.preview_install(target, selection.token)
        path.write_bytes(_AGENT + b"source changed\n")
        with self.fail_code("stale_preview"):
            self.service.apply(target, preview.token)
        selection = self.service.capture(locator)
        preview = self.service.preview_install(target, selection.token)
        self.time += 301
        with self.fail_code("stale_preview"):
            self.service.apply(target, preview.token)
        self.assertFalse((root / ".claude").exists())

    def test_reconnect_checks_same_family_and_exact_bytes_then_reattaches_explicitly(self):
        src = self.loc(self.a)
        path = self.write(self.projects[self.a], ".claude/agents/check.md", _AGENT)
        dst = self.loc(self.b)
        pin = self.install(dst, src).pin
        path.unlink()
        self.assertEqual(self.service.check_updates(dst).source_status, "unavailable")
        replacement = self.loc(self.a, slug="replacement")
        path = self.write(self.projects[self.a], ".claude/agents/replacement.md", _AGENT + b"other\n")
        with self.assertRaises(MutationError):
            self.service.preview_reconnect(dst, replacement)
        with self.assertRaises(MutationError):
            self.service.preview_reconnect(dst, UserAsset("skills", "check"))
        path.write_bytes(_AGENT)
        preview = self.service.preview_reconnect(dst, replacement)
        self.assertEqual(self.origins.get(pin.source_id), src)
        self.service.reconnect(dst, preview.token)
        self.assertEqual(self.origins.get(pin.source_id), replacement)
        restarted_store = LocalOriginBindings(self.root / "origin-state")
        self.assertEqual(restarted_store.get(pin.source_id), replacement)
        self.assertFalse(restarted_store.bind(pin.source_id, src, src))
        self.assertEqual(self.service.check_updates(dst).source_status, "current")
        with self.fail_code("stale_preview"):
            self.service.reconnect(dst, preview.token)
        path.write_bytes(_AGENT + b"new\n")
        self.assertEqual(self.service.check_updates(dst).source_status, "update_available")

    def test_project_guard_refuses_link_and_invalid_lockfile(self):
        source, locator = self.agent_source()
        target = self.loc(self.a)
        root = self.projects[self.a]
        selected = self.service.capture(locator)
        parent = root / ".claude/agents"
        parent.mkdir(parents=True)
        (parent / "check.md").symlink_to(source)
        with self.assertRaises(MutationError):
            self.service.preview_install(target, selected.token)
        (parent / "check.md").unlink()
        lock = self.write(root, LOCKFILE_NAME, b'{"schemaVersion":2,"installs":[]}\n')
        with self.fail_code("invalid_lockfile"):
            self.service.preview_install(target, selected.token)
        self.assertEqual(lock.read_bytes(), b'{"schemaVersion":2,"installs":[]}\n')

    def test_managed_edit_requires_a_new_origin_and_keeps_original_pin(self):
        _, user = self.agent_source()
        managed = self.loc(self.a)
        original = self.install(managed, user).pin
        path = self.projects[self.a] / ".claude/agents/check.md"
        path.write_bytes(_AGENT + b"local edits\n")
        with self.assertRaises(MutationError):
            self.service.capture(managed)
        selected = self.service.capture(managed, save_as_origin=True)
        self.assertNotEqual(selected.source_id, original.source_id)
        target = self.loc(self.b)
        preview = self.service.preview_install(target, selected.token)
        self.service.apply(target, preview.token)
        self.assertEqual((self.projects[self.b] / ".claude/agents/check.md").read_bytes(), path.read_bytes())
        self.assertEqual(decode_lockfile((self.projects[self.a] / LOCKFILE_NAME).read_bytes()), (original,))

    def test_policy_failure_prevents_staging_and_audit_excludes_paths_and_content(self):
        _, source = self.agent_source()
        target = self.loc(self.a)
        preview = self.service.preview_install(target, self.service.capture(source).token)
        self.reject_git = True
        with self.fail_code("git_policy"):
            self.service.apply(target, preview.token)
        self.assertFalse((self.projects[self.a] / ".claude").exists())
        self.assertEqual(self.service.pending(target), ())
        (event,) = self.audit.read_recent()
        self.assertEqual(event["outcome"], "failed")
        self.assertEqual(event["errorType"], "git_policy")
        self.assertNotIn(str(self.root), self.audit.path.read_text())
        self.assertNotIn("Check it", self.audit.path.read_text())

    def test_policy_change_after_intent_retains_pending_work_and_publishes_nothing(self):
        _, source = self.agent_source()
        target = self.loc(self.a)
        preview = self.service.preview_install(target, self.service.capture(source).token)
        original = self.service._validate_git
        reject_on = len(self.validations) + 2

        def block_under_lock(*args):
            decision = original(*args)
            if len(self.validations) == reject_on:
                raise MutationError("Git policy changed during staging.", 422, code="git_policy")
            return decision

        with patch.object(self.service, "_validate_git", block_under_lock):
            with self.fail_code("recovery_required"):
                self.service.apply(target, preview.token)
        root = self.projects[self.a]
        self.assertFalse((root / ".claude").exists())
        self.assertFalse((root / LOCKFILE_NAME).exists())
        self.assertEqual(len(self.service.pending(target)), 1)

    def test_link_racing_with_an_external_edit_preserves_the_file_and_reports_drift(self):
        _, source = self.agent_source()
        target = self.loc(self.a)
        root = self.projects[self.a]
        path = self.write(root, ".claude/agents/check.md", _AGENT)
        selection = self.service.capture(source)
        preview = self.service.preview_install(target, selection.token, link_existing=True)
        original = filesystem._NativeRename.__call__

        def edit(rename, src_fd, source, dst_fd, destination, *, exchange):
            if destination == LOCKFILE_NAME:
                path.write_bytes(_AGENT + b"outside edit\n")
            return original(rename, src_fd, source, dst_fd, destination, exchange=exchange)

        with patch.object(filesystem._NativeRename, "__call__", edit):
            with self.fail_code("link_drift"):
                self.service.apply(target, preview.token)
        self.assertEqual(path.read_bytes(), _AGENT + b"outside edit\n")
        self.assertEqual(decode_lockfile((root / LOCKFILE_NAME).read_bytes()), (preview.pin,))
        self.assertEqual(self.service.check_updates(target).local_status, "modified")

    def test_invalid_project_origin_record_cannot_be_reinterpreted_as_user(self):
        source = self.loc(self.a)
        self.write(self.projects[self.a], ".claude/agents/check.md", _AGENT)
        selected = self.service.capture(source)
        mapping = self.root / "origin-state/project-origins.json"
        payload = json.loads(mapping.read_bytes())
        payload["origins"][str(selected.source_id)]["project_id"] = "invalid uuid"
        mapping.write_text(json.dumps(payload))
        with self.assertRaises(MutationError) as failure:
            self.origins.get(selected.source_id)
        self.assertEqual(failure.exception.status, 503)

    def test_interrupted_payload_and_lockfile_require_fresh_authority(self):
        _, locator = self.agent_source()
        target = self.loc(self.a)
        root = self.projects[self.a]
        live = root / ".claude/agents/check.md"
        preview = self.service.preview_install(target, self.service.capture(locator).token)
        original = filesystem._NativeRename.__call__

        def interrupt(rename, src_fd, source, dst_fd, destination, *, exchange):
            if destination == LOCKFILE_NAME:
                raise KeyboardInterrupt
            return original(rename, src_fd, source, dst_fd, destination, exchange=exchange)

        with patch.object(filesystem._NativeRename, "__call__", interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.service.apply(target, preview.token)
        self.assertTrue(live.exists())
        self.assertFalse((root / LOCKFILE_NAME).exists())
        restarted = self.make_service()
        (transaction,) = restarted.pending(target)
        self.assertEqual(restarted.pending(self.loc(self.b)), ())
        next_preview = restarted.preview_install(target, restarted.capture(locator).token, link_existing=True)
        with self.fail_code("recovery_required"):
            restarted.apply(target, next_preview.token)
        with self.fail_code("recovery_required"):
            self.publishers[self.a].recover(transaction)
        self.assertEqual(restarted.pending(target), (transaction,))
        self.assertEqual(live.read_bytes(), _AGENT)
        self.assertFalse((root / LOCKFILE_NAME).exists())
