from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID, uuid4

from harness_asset_manager.application.agents.ledger import AgentBindingLedger
from harness_asset_manager.application.agents.store import AgentStore
from harness_asset_manager.application.projects import filesystem
from harness_asset_manager.application.projects.contracts import (
    SINGLE_FILE_NAME,
    RevisionFile,
)
from harness_asset_manager.application.projects.discovery import (
    AssetFamily,
    ProjectAssetLocator,
)
from harness_asset_manager.application.projects.lockfile import (
    LOCKFILE_NAME,
    InstallPin,
    encode_lockfile,
    project_asset_path,
)
from harness_asset_manager.application.projects.registry import (
    FileIdentity,
    ProjectRegistry,
)
from harness_asset_manager.application.projects.revisions import snapshot_digest
from harness_asset_manager.application.projects.transfers import UserAsset
from harness_asset_manager.application.projects.user_imports import (
    ImportPublicationPlan,
    ImportStage,
    ProjectUserImports,
)
from harness_asset_manager.application.skills.store import SkillStore
from harness_asset_manager.application.slash_commands.store import (
    SlashCommandStore,
    SlashCommandStorePaths,
)
from harness_asset_manager.application.slash_commands.sync_state import (
    SlashCommandSyncStateStore,
)
from harness_asset_manager.atomic_files import file_lock
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import ProjectHarness
from harness_asset_manager.harness.kernel import HarnessKernelService
from harness_asset_manager.harness.support_store import HarnessSupportStore

_AGENT = b"---\r\nname: Check\r\ndescription: Review\r\nskills: [audit]\r\n---\r\nUse the audit skill.\r\n"
_SKILL = b"---\nname: audit\ndescription: Audit package\n---\nRun when requested.\n"
_COMMAND = b'---\r\ndescription: "Review"\r\n# local metadata\r\nallowed-tools: Read\r\n---\r\n\r\nReview $ARGUMENTS.\r\n'


class FixturePublication:
    """Exercise native guarded renames and intent with an import-specific fixture adapter.

    This adapter's scope is the isolated fixture root. Its public recovery
    checks purpose-equivalent target paths and requires a complete exact prefix.
    The fixture uses the base journal's asset_transfer purpose internally.
    """

    def __init__(self, root: Path, storage: Path) -> None:
        self.root = root
        storage.mkdir(mode=0o700)
        self.journal = filesystem.JournaledPublisher(
            root, FileIdentity.from_stat(root.stat()), storage, FileIdentity.from_stat(storage.stat()),
        )
        self.calls: list[ImportPublicationPlan] = []
        self.targets: dict[UUID, tuple[Path, Path]] = {}
        self.before_guard: Callable[[ImportStage], None] = lambda _stage: None
        self.after_guard: Callable[[ImportStage], None] = lambda _stage: None
        self.interrupt_completion = False

    def pending(self) -> tuple[UUID, ...]:
        return self.journal.pending()

    def apply(self, plan: ImportPublicationPlan, *, before_publish: Callable[[ImportStage], None]) -> UUID:
        self.calls.append(plan)
        writes = tuple(
            replace(creation.write, path=PurePosixPath((creation.parent / creation.write.path).relative_to(self.root)))
            for creation in (plan.asset, plan.receipt)
        )
        stages: dict[PurePosixPath, ImportStage] = {writes[0].path: "asset", writes[1].path: "receipt"}

        def guard(path: PurePosixPath) -> None:
            stage = stages[path]
            self.before_guard(stage)
            before_publish(stage)
            self.after_guard(stage)

        write = filesystem._write

        def write_or_interrupt(fd: int, name: str, content: bytes, mode: int = 0o600) -> None:
            if self.interrupt_completion and name == "complete":
                raise OSError("fixture interrupted after receipt publication")
            write(fd, name, content, mode)

        with ExitStack() as stack:
            for lock in plan.locks:
                stack.enter_context(file_lock(lock))
            with patch.object(filesystem, "_write", write_or_interrupt):
                try:
                    return self.journal.apply(writes, before_publish=guard)
                except MutationError:
                    for transaction_id in self.journal.pending():
                        self.targets.setdefault(transaction_id, (plan.asset.logical_path, plan.receipt.logical_path))
                    raise

    def confirm_published(self, transaction_id: UUID, *, asset: Path, receipt: Path, locks: tuple[Path, ...]) -> None:
        journal = self.journal
        try:
            with ExitStack() as stack:
                for lock in locks:
                    stack.enter_context(file_lock(lock))
                storage = stack.enter_context(journal._open_storage(exclusive=True))
                root = stack.enter_context(journal._open_root())
                tx = stack.enter_context(filesystem._directory(storage, transaction_id.hex))
                intent = journal._load(tx)
                paths = tuple(PurePosixPath(step.path) for step in intent.steps)
                parents = tuple(stack.enter_context(filesystem._parent(root, path)) for path in paths)
                if len(paths) != 2 or self.targets.get(transaction_id) != (asset, receipt):
                    raise ValueError("Unexpected fixture recovery paths.")
                journal._reachable(storage, root, tx, transaction_id, intent, parents)
                if journal._prefix(tx, intent, parents) != 2:
                    raise ValueError("Incomplete fixture recovery prefix.")
                if not journal._complete(tx):
                    journal._resume(filesystem._NativeRename(), storage, root, tx, transaction_id, intent, parents)
        except (OSError, ValueError, MutationError):
            raise MutationError("Fixture recovery requires inspection.", 409, code="recovery_required") from None


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires native guarded publication")
class ProjectUserImportTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        subprocess.run(["git", "init", "-q", self.checkout], capture_output=True, check=True)
        self.registry = ProjectRegistry(self.root / "registry.json")
        project, _ = self.registry.register(str(self.checkout), "Test", ("claude", "codex"))
        self.project_id = project.id
        self.home = self.root / "home"
        self.home.mkdir()
        self.data = self.root / "data"
        self.data.mkdir()
        self.local = self.root / "state"
        self.local.mkdir(mode=0o700)
        self.receipts = self.local / "imports"
        self.receipts.mkdir(mode=0o700)
        self.skills = SkillStore(self.data / "skills", self.data / "skills-manifest.json")
        self.agent_writes: list[str] = []
        self.agents = AgentStore(self.data / "agents", self.agent_writes.append)
        command_root = self.data / "slash-commands"
        command_root.mkdir()
        self.commands = SlashCommandStore(SlashCommandStorePaths(command_root, command_root / "commands"))
        self.agent_ledger = AgentBindingLedger(self.data / "bindings.json", home=self.home)
        self.command_state = SlashCommandSyncStateStore(command_root / "sync-state.json", home=self.home)
        self.support = HarnessSupportStore(self.data / "settings.json")
        self.kernel = HarnessKernelService.from_environment(
            {"HOME": str(self.home), "PATH": os.environ["PATH"]}, support_store=self.support,
        )
        self.publisher = FixturePublication(self.root, self.local / "journal")
        self.time = 0.0
        self.imports = self.make_service()

    def make_service(self) -> ProjectUserImports:
        return ProjectUserImports(
            self.registry, self.skills, self.agents, self.commands, kernel=self.kernel,
            agent_ledger=self.agent_ledger, agent_reconcile_lock=self.data / "agent-reconcile.lock",
            command_sync_state=self.command_state, shared_data_dir=self.data,
            local_receipts=self.receipts, publication=self.publisher, now=lambda: self.time,
        )

    @staticmethod
    def put(path: Path, data: bytes, mode: int = 0o644) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(mode)
        return path

    def source(
        self, family: AssetFamily, content: bytes, *, harness: ProjectHarness = "claude",
    ) -> tuple[ProjectAssetLocator, Path]:
        slug = "check"
        locator = ProjectAssetLocator(self.project_id, harness, family, slug)
        path = self.checkout / project_asset_path(harness, family, slug)
        return locator, self.put(path / "SKILL.md" if family == "skills" else path, content)

    @contextmanager
    def code(self, code: str) -> Iterator[None]:
        with self.assertRaises(MutationError) as raised:
            yield
        self.assertEqual(raised.exception.code, code)

    def test_full_skill_package_from_each_supported_harness(self) -> None:
        harnesses: tuple[ProjectHarness, ...] = ("claude", "codex")
        for harness in harnesses:
            with self.subTest(harness=harness):
                source, manifest = self.source("skills", _SKILL, harness=harness)
                binary, script = b"\x00\x01\xff", b"#!/bin/sh\nexit 77\n"
                self.put(manifest.parent / "a" / "blob", binary)
                self.put(manifest.parent / "bin" / "script", script, 0o755)
                target = UserAsset("skills", f"{harness}-audit")
                had_lock = self.skills.lock_path.exists()
                preview = self.imports.preview(source, target)
                self.assertFalse(preview.destination_path.exists())
                self.assertFalse(preview.receipt_path.exists())
                self.assertEqual(self.skills.lock_path.exists(), had_lock)
                self.assertEqual([change.path.as_posix() for change in preview.changes], [
                    f"{target.slug}/SKILL.md", f"{target.slug}/a/blob", f"{target.slug}/bin/script",
                ])
                result = self.imports.apply(target, preview.token)
                self.assertEqual(result.receipt, preview.receipt)
                self.assertEqual((preview.destination_path / "SKILL.md").read_bytes(), _SKILL)
                self.assertEqual((preview.destination_path / "a/blob").read_bytes(), binary)
                self.assertEqual((preview.destination_path / "bin/script").read_bytes(), script)
                self.assertTrue((preview.destination_path / "bin/script").stat().st_mode & 0o100)
                self.assertEqual(preview.receipt_path.read_bytes(), result.receipt.encode())
                packages = self.skills.scan().packages
                self.assertIn(preview.destination_path, {row.package.root_path for row in packages})
                self.assertFalse(self.skills.manifest_path.exists())
                self.assertFalse((self.home / ".claude").exists())

    def test_agent_bytes_and_existing_live_bindings_are_untouched(self) -> None:
        source, _ = self.source("agents", _AGENT)
        # A live sibling uses a canonical symlink and a rendered Codex output.
        existing = self.put(self.agents.path_for("other"), _AGENT)
        live = self.home / ".claude/agents/other.md"
        live.parent.mkdir(parents=True)
        live.symlink_to(existing)
        rendered = self.put(self.home / ".codex/agents/other.toml", b'name = "other"\n')
        ledger = b'{"version":2,"agents":{"other":{"claude":{"target":"~/.claude/agents/other.md"}}}}\n'
        self.put(self.agent_ledger.path, ledger)
        original_inode = live.lstat().st_ino
        target = UserAsset("agents", "imported")
        preview = self.imports.preview(source, target)
        self.imports.apply(target, preview.token)
        self.assertEqual(self.agents.path_for("imported").read_bytes(), _AGENT)
        agent = self.agents.get("imported")
        assert agent is not None
        self.assertEqual(agent.skills, ("audit",))
        self.assertEqual(live.lstat().st_ino, original_inode)
        self.assertEqual(os.readlink(live), str(existing))
        self.assertEqual(live.read_bytes(), _AGENT)
        self.assertEqual(rendered.read_bytes(), b'name = "other"\n')
        self.assertEqual(self.agent_ledger.path.read_bytes(), ledger)
        self.assertEqual(self.agent_writes, [])
        self.assertEqual(tuple(live.parent.iterdir()), (live,))
        self.assertFalse(self.skills.root.exists())

    def test_claude_command_import_preserves_pin_and_writes_exact_receipt(self) -> None:
        source, original = self.source("slash_commands", _COMMAND)
        installed = snapshot_digest((RevisionFile(SINGLE_FILE_NAME, _COMMAND, False),))
        origin = uuid4()
        upstream = snapshot_digest((RevisionFile(SINGLE_FILE_NAME, b"upstream canonical command", False),))
        lockfile = encode_lockfile((InstallPin("claude", "slash_commands", "check", origin, upstream, installed),))
        self.put(self.checkout / LOCKFILE_NAME, lockfile)
        target = UserAsset("slash_commands", "renamed")
        preview = self.imports.preview(source, target, revision=upstream)
        self.imports.apply(target, preview.token)
        command = self.commands.require_command(target.slug)
        self.assertEqual((command.name, command.description, command.prompt), ("renamed", "Review", "Review $ARGUMENTS."))
        self.assertEqual(command.frontmatter, ('description: "Review"', "# local metadata", "allowed-tools: Read"))
        canonical = snapshot_digest((RevisionFile(SINGLE_FILE_NAME, preview.destination_path.read_bytes(), False),))
        self.assertEqual(json.loads(preview.receipt_path.read_bytes()), {
            "schemaVersion": 1,
            "destination": {"family": "slash_commands", "slug": "renamed"},
            "importedFrom": {"projectId": str(self.project_id), "harness": "claude",
                             "family": "slash_commands", "slug": "check"},
            "sourceId": str(origin),
            "sourceRevision": upstream,
            "projectDigest": installed,
            "canonicalDigest": canonical,
            "rendererVersion": "claude-command-to-user-toml-v1",
        })
        self.assertNotEqual(canonical, upstream)
        self.assertEqual(original.read_bytes(), _COMMAND)
        self.assertEqual((self.checkout / LOCKFILE_NAME).read_bytes(), lockfile)
        self.assertFalse(self.command_state.path.exists())
        self.assertFalse((self.home / ".claude").exists())

    def test_create_rejects_canonical_occupancy_and_live_reservations(self) -> None:
        source, _ = self.source("agents", _AGENT)
        existing = self.put(self.agents.path_for("taken"), b"outside")
        with self.code("collision"):
            self.imports.preview(source, UserAsset("agents", "taken"))
        self.assertEqual(existing.read_bytes(), b"outside")
        dangling = self.agents.path_for("dangling")
        dangling.symlink_to(self.root / "absent")
        with self.code("collision"):
            self.imports.preview(source, UserAsset("agents", "dangling"))
        self.support.set_enabled("claude", False)
        live = self.home / ".claude/agents/aliased.md"
        live.parent.mkdir(parents=True)
        live.symlink_to(self.agents.path_for("reserved"))
        with self.code("collision"):
            self.imports.preview(source, UserAsset("agents", "reserved"))
        with self.code("collision"):
            self.imports.preview(source, UserAsset("agents", "aliased"))
        self.assertTrue(live.is_symlink())
        self.assertFalse(live.exists())
        self.assertEqual(self.publisher.calls, [])

    def test_receipts_cannot_be_written_into_any_live_harness_root(self) -> None:
        source, _ = self.source("agents", _AGENT)
        self.receipts = self.home / ".claude/commands/private"
        service = self.make_service()
        with self.assertRaises(MutationError) as raised:
            service.preview(source, UserAsset("agents", "imported"))
        self.assertEqual(raised.exception.status, 422)
        self.assertFalse((self.home / ".claude").exists())

    def test_categorized_scoped_skill_and_dangling_command_reservations(self) -> None:
        source, _ = self.source("skills", _SKILL)
        binding = self.home / ".hermes/profiles/example/skills/harnessam/other-name"
        binding.parent.mkdir(parents=True)
        binding.symlink_to(self.skills.root / "reserved")
        with self.code("collision"):
            self.imports.preview(source, UserAsset("skills", "reserved"))
        source, _ = self.source("slash_commands", _COMMAND)
        live = self.home / ".claude/commands/occupied.md"
        live.parent.mkdir(parents=True)
        live.symlink_to(self.home / "missing.md")
        with self.code("collision"):
            self.imports.preview(source, UserAsset("slash_commands", "occupied"))

    def test_unusable_ledger_records_still_reserve_names(self) -> None:
        fixtures: tuple[tuple[AssetFamily, bytes, Path, bytes], ...] = (
            ("skills", _SKILL, self.skills.manifest_path, b'{"entries":[{"packageDir":"reserved"}]}'),
            ("agents", _AGENT, self.agent_ledger.path, b'{"agents":{"reserved":{"retired":{"target":"absent"}}}}'),
            ("slash_commands", _COMMAND, self.command_state.path, b'{"reserved":{"retired":{"path":"absent"}}}'),
        )
        for family, data, state_path, state in fixtures:
            with self.subTest(family=family):
                locator, _ = self.source(family, data)
                self.put(state_path, state)
                with self.code("collision"):
                    self.imports.preview(locator, UserAsset(family, "reserved"))
                self.assertEqual(state_path.read_bytes(), state)

    def test_refuses_symlink_source_and_edited_managed_source(self) -> None:
        source, path = self.source("agents", _AGENT)
        destination = UserAsset("agents", "imported")
        external = self.put(self.root / "outside.md", _AGENT)
        path.unlink()
        path.symlink_to(external)
        with self.assertRaises(MutationError):
            self.imports.preview(source, destination)
        path.unlink()
        self.put(path, _AGENT)
        digest = snapshot_digest((RevisionFile(SINGLE_FILE_NAME, _AGENT + b"earlier", False),))
        self.put(
            self.checkout / LOCKFILE_NAME,
            encode_lockfile((InstallPin("claude", "agents", "check", uuid4(), digest, digest),)),
        )
        with self.code("source_modified"):
            self.imports.preview(source, destination)

    def test_stale_source_and_receipt_consume_token_without_writes(self) -> None:
        source, path = self.source("agents", _AGENT)
        target = UserAsset("agents", "imported")
        preview = self.imports.preview(source, target)
        path.write_bytes(_AGENT + b"local edit\n")
        with self.code("stale_preview"):
            self.imports.apply(target, preview.token)
        self.put(path, _AGENT)
        with self.code("stale_preview"):
            self.imports.apply(target, preview.token)

        preview = self.imports.preview(source, target)
        # Introduce a receipt even when the newly occupied name was a missing parent.
        self.put(preview.receipt_path, b"older receipt\n")
        with self.code("stale_preview"):
            self.imports.apply(target, preview.token)
        self.assertEqual(preview.receipt_path.read_bytes(), b"older receipt\n")
        self.assertFalse(preview.destination_path.exists())
        self.assertEqual(self.publisher.calls, [])

    def test_stale_token_scope_expiry_and_lockfile(self) -> None:
        source, _ = self.source("agents", _AGENT)
        target = UserAsset("agents", "imported")
        preview = self.imports.preview(source, target)
        with self.code("stale_preview"):
            self.imports.apply(UserAsset("agents", "different"), preview.token)
        with self.code("stale_preview"):
            self.imports.apply(target, preview.token)
        expired = self.imports.preview(source, target).token
        self.time = 301
        with self.code("stale_preview"):
            self.imports.apply(target, expired)
        preview = self.imports.preview(source, target)
        self.put(self.checkout / LOCKFILE_NAME, encode_lockfile(()))
        with self.code("stale_preview"):
            self.imports.apply(target, preview.token)
        preview = self.imports.preview(source, target)
        subprocess.run(
            ["git", "-C", self.checkout, "symbolic-ref", "HEAD", "refs/heads/different"],
            capture_output=True, check=True,
        )
        with self.code("stale_preview"):
            self.imports.apply(target, preview.token)

    def test_changes_after_intent_refuse_publication_and_report_pending(self) -> None:
        source, path = self.source("agents", _AGENT)
        target = UserAsset("agents", "imported")
        preview = self.imports.preview(source, target)

        def change_source(stage: ImportStage) -> None:
            if stage == "asset":
                path.write_bytes(_AGENT + b"changed before canonical publication")

        self.publisher.before_guard = change_source
        with self.code("recovery_required"):
            self.imports.apply(target, preview.token)
        (intent,) = self.imports.pending()
        self.assertFalse(preview.destination_path.exists())
        self.assertFalse(preview.receipt_path.exists())
        with self.code("recovery_required"):
            self.make_service().confirm_published(target, intent)

    def test_binding_created_after_preview_never_becomes_live_through_import(self) -> None:
        source, _ = self.source("agents", _AGENT)
        target = UserAsset("agents", "imported")
        preview = self.imports.preview(source, target)
        live = self.home / ".claude/agents/alias.md"
        live.parent.mkdir(parents=True)
        live.symlink_to(preview.destination_path)
        with self.code("stale_preview"):
            self.imports.apply(target, preview.token)
        self.assertTrue(live.is_symlink())
        self.assertFalse(live.exists())
        self.assertFalse(preview.receipt_path.exists())
        self.assertEqual(self.publisher.calls, [])

    def test_asset_only_outcome_preserves_concurrent_receipt_and_stays_pending(self) -> None:
        source, _ = self.source("agents", _AGENT)
        target = UserAsset("agents", "imported")
        preview = self.imports.preview(source, target)

        def race_receipt(stage: ImportStage) -> None:
            if stage == "receipt":
                self.put(preview.receipt_path, b"outside receipt\n")

        self.publisher.after_guard = race_receipt
        with self.code("recovery_required"):
            self.imports.apply(target, preview.token)
        (intent,) = self.imports.pending()
        self.assertEqual(preview.destination_path.read_bytes(), _AGENT)
        self.assertEqual(preview.receipt_path.read_bytes(), b"outside receipt\n")
        preview.destination_path.write_bytes(b"outside canonical edit\n")
        with self.code("recovery_required"):
            self.make_service().confirm_published(target, intent)
        self.assertEqual(preview.destination_path.read_bytes(), b"outside canonical edit\n")
        self.assertEqual(preview.receipt_path.read_bytes(), b"outside receipt\n")
        self.assertEqual(self.imports.pending(), (intent,))

    def test_recovery_confirms_only_a_complete_exact_transaction(self) -> None:
        source, _ = self.source("agents", _AGENT)
        target = UserAsset("agents", "imported")
        preview = self.imports.preview(source, target)
        self.publisher.interrupt_completion = True
        with self.code("recovery_required"):
            self.imports.apply(target, preview.token)
        self.publisher.interrupt_completion = False
        (intent,) = self.imports.pending()
        restarted = self.make_service()
        self.assertEqual(restarted.pending(), (intent,))
        receipt = preview.receipt_path.read_bytes()
        with self.code("recovery_required"):
            restarted.confirm_published(UserAsset("agents", "different"), intent)
        preview.receipt_path.write_bytes(b"outside edit")
        with self.code("recovery_required"):
            restarted.confirm_published(target, intent)
        self.assertEqual(preview.receipt_path.read_bytes(), b"outside edit")
        preview.receipt_path.write_bytes(receipt)
        restarted.confirm_published(target, intent)
        self.assertEqual(restarted.pending(), ())
        self.assertEqual(preview.destination_path.read_bytes(), _AGENT)


if __name__ == "__main__":
    unittest.main()
