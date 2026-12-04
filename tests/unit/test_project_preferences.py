from __future__ import annotations

import stat
import sys
import unittest
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Literal
from unittest.mock import patch
from uuid import UUID, uuid4

from harness_asset_manager.application.mutation_audit import MutationAuditJournal
from harness_asset_manager.application.projects import filesystem
from harness_asset_manager.application.projects.filesystem import (
    JournaledPublisher,
    Write,
)
from harness_asset_manager.application.projects.git_portability import GitCandidate
from harness_asset_manager.application.projects.preference_transactions import (
    SETTINGS_PATH,
    PreferenceTransactions,
)
from harness_asset_manager.application.projects.preferences import (
    PreferenceChange,
    PreferenceLocator,
    PreferencePreview,
    ProjectPreferencesService,
)
from harness_asset_manager.application.projects.publication_storage import (
    PublicationStorage,
    verify_project_preference_candidate,
)
from harness_asset_manager.application.projects.registry import (
    FileIdentity,
    ProjectRegistry,
)
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import (
    PreferenceKey,
    supported_harness_definitions,
)
from harness_asset_manager.harness.kernel import HarnessKernelService
from harness_asset_manager.harness.resolution import ResolutionContext
from harness_asset_manager.harness.support_store import HarnessSupportStore
from harness_asset_manager.hashing import hash_bytes
from tests.unit.test_project_registry import git

KEYS: tuple[PreferenceKey, ...] = ("showTurnDuration", "spinnerTipsEnabled")
SOURCE = b'{"env":{"TOKEN":"source-fixture-private"},"showTurnDuration":true,"spinnerTipsEnabled":false}'
DESTINATION = (
    b' \r\n{\t"showTurn\\u0044uration" \t: false  ,\r\n'
    b'  "env": { "TOKEN": "destination-fixture-private" },\r\n'
    b'  "permissions" : [{"showTurnDuration": false}, "\xc3\xa9", 1e+02] \t\r\n}\r\n '
)
PATCHED = DESTINATION.replace(b": false  ,", b": true  ,", 1).replace(
    b"1e+02] ", b'1e+02], "spinnerTipsEnabled": false ',
)


class FixtureJournal:
    """Inject external changes around the real journal's publication checks."""

    def __init__(self, root: Path, storage: Path) -> None:
        self.publisher = JournaledPublisher(root, identity(root), storage, identity(storage))
        self.storage = storage
        self.calls: list[Write] = []
        self.on_staged: Callable[[], object] | None = None
        self.before_rename: Callable[[], object] | None = None
        self.after_rename: Callable[[], object] | None = None
        self.error: MutationError | None = None

    def apply(
        self, writes: tuple[Write, ...], *, before_publish: Callable[[PurePosixPath], None],
        purpose: Literal["copy_preferences"],
    ) -> UUID:
        assert purpose == "copy_preferences"
        (write,) = writes
        if self.error is not None:
            raise self.error
        native_rename = filesystem._NativeRename.__call__

        def guarded_publish(path: PurePosixPath) -> None:
            if self.on_staged is not None:
                self.on_staged()
            before_publish(path)
            self.calls.append(write)

        def rename(rename, source_fd, source, target_fd, target, *, exchange):
            publishing = source == "0" and target == write.path.name
            if publishing and self.before_rename is not None:
                self.before_rename()
            native_rename(rename, source_fd, source, target_fd, target, exchange=exchange)
            if publishing and self.after_rename is not None:
                self.after_rename()

        with patch.object(filesystem._NativeRename, "__call__", rename):
            return self.publisher.apply(writes, before_publish=guarded_publish, purpose=purpose)

    def recover(
        self, transaction_id: UUID, *, confirm_published: frozenset[PurePosixPath],
        purpose: Literal["copy_preferences"],
    ) -> None:
        self.publisher.recover(transaction_id, confirm_published=confirm_published, purpose=purpose)


def identity(path: Path) -> FileIdentity:
    return FileIdentity.from_stat(path.lstat())


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires native guarded rename")
class ProjectPreferencesTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.home = self.base / "home"
        self.checkout = self.base / "checkout"
        self.user_path = self.home / ".claude" / "settings.json"
        self.project_path = self.checkout / ".claude" / "settings.json"
        self.user_path.parent.mkdir(parents=True)
        self.project_path.parent.mkdir(parents=True)
        git(self.checkout, "init", "-q", "--initial-branch=main")
        self.registry = ProjectRegistry(self.base / "state" / "projects.json")
        self.project, _ = self.registry.register(str(self.checkout), "Fixture", ("claude",))
        self.user = PreferenceLocator(None, KEYS)
        self.target = PreferenceLocator(self.project.id, KEYS)
        kernel = HarnessKernelService(
            definitions=supported_harness_definitions(),
            context=ResolutionContext({}, "macos", "darwin", self.home, self.home, self.home, self.home),
            support_store=HarnessSupportStore(self.base / "state" / "support.json"),
        )
        self.audit = MutationAuditJournal(self.base / "state" / "audit.jsonl")
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.journals: dict[UUID | None, FixtureJournal] = {}
        for scope, root in ((None, self.home), (self.project.id, self.checkout)):
            storage = self.base / ("user-recovery" if scope is None else "project-recovery")
            storage.mkdir(mode=0o700)
            self.journals[scope] = FixtureJournal(root, storage)
        self.journal = self.journals[self.project.id]
        self.portability_checks: list[tuple[UUID, Path, PurePosixPath, bytes]] = []
        self.on_verify_project: Callable[[], None] | None = None
        self.transactions = PreferenceTransactions(self.journal_for, verify_project=self.verify_project)
        self.service = ProjectPreferencesService(
            self.registry, kernel, transactions=self.transactions, audit=self.audit, now=lambda: self.now,
        )
        self.user_path.write_bytes(SOURCE)
        self.project_path.write_bytes(DESTINATION)
        self.kernel = kernel

    def journal_for(self, scope: UUID | None, root: Path, root_identity: FileIdentity) -> FixtureJournal:
        self.assertEqual(root, self.home if scope is None else self.checkout)
        self.assertEqual(root_identity, identity(root))
        return self.journals[scope]

    def verify_project(self, scope: UUID, root: Path, candidate: GitCandidate) -> None:
        self.portability_checks.append((scope, root, candidate.path, candidate.content))
        if self.on_verify_project is not None:
            self.on_verify_project()

    def preview(self) -> PreferencePreview:
        return self.service.preview(self.project.id, self.user, self.target)

    def test_private_storage_and_git_preflight_allow_only_portable_settings(self) -> None:
        storage = PublicationStorage(self.base / "state")
        self.assertEqual(storage.pending(self.project.id, self.checkout, identity(self.checkout)), ())
        self.assertFalse((self.base / "state" / "project-publication").exists())
        transactions = PreferenceTransactions(
            storage.journal_for,
            verify_project=lambda scope, root, candidate: verify_project_preference_candidate(
                self.registry, scope, root, candidate,
            ),
        )
        service = ProjectPreferencesService(self.registry, self.kernel, transactions=transactions, audit=self.audit)
        ignore = self.checkout / ".gitignore"
        ignore.write_text(".claude/settings.json\n")
        with self.assertRaises(MutationError) as ignored:
            service.preview(self.project.id, self.user, self.target)
        self.assertEqual(ignored.exception.code, "git_not_portable")
        ignore.unlink()
        preview = service.preview(self.project.id, self.user, self.target)
        ignore.write_text(".claude/settings.json\n")
        with self.assertRaises(MutationError) as refused:
            service.apply(self.project.id, preview.token)
        self.assertEqual(refused.exception.status, 409)
        self.assertEqual(refused.exception.code, "git_not_portable")
        self.assertEqual(self.project_path.read_bytes(), DESTINATION)
        self.assertFalse((self.base / "state" / "project-publication").exists())
        ignore.unlink()
        preview = service.preview(self.project.id, self.user, self.target)
        self.assertTrue(service.apply(self.project.id, preview.token).changed)
        self.assertEqual(self.project_path.read_bytes(), PATCHED)
        self.assertEqual(storage.pending(self.project.id, self.checkout, identity(self.checkout)), ())
        scopes = self.base / "state" / "project-publication"
        self.assertEqual([path.name for path in scopes.iterdir()], [self.project.id.hex])
        self.assertEqual(stat.S_IMODE((scopes / self.project.id.hex).stat().st_mode), 0o700)

    def test_both_directions_preserve_every_unselected_byte_and_redact_outputs(self) -> None:
        for source, source_path, target, target_path in (
            (self.user, self.user_path, self.target, self.project_path),
            (self.target, self.project_path, self.user, self.user_path),
        ):
            with self.subTest(target=target):
                source_path.write_bytes(SOURCE)
                target_path.write_bytes(DESTINATION)
                mode = 0o640 if target.project_id is None else 0o604
                target_path.chmod(mode)
                local = target_path.with_name("settings.local.json")
                local.write_bytes(b"local-fixture-private: invalid settings")
                one_key = replace(source, keys=(KEYS[1],))
                self.assertEqual(self.service.read(one_key), {"spinnerTipsEnabled": False})
                self.assertEqual(self.service.read(target), {"showTurnDuration": False})
                preview = self.service.preview(self.project.id, source, replace(target, keys=KEYS[::-1]))
                self.assertEqual(preview.destination_path, target_path)
                self.assertEqual(preview.effect, "patch")
                self.assertEqual(preview.changes, (
                    PreferenceChange("showTurnDuration", False, True),
                    PreferenceChange("spinnerTipsEnabled", None, False),
                ))
                self.assertEqual(target_path.read_bytes(), DESTINATION)
                result = self.service.apply(self.project.id, preview.token)
                self.assertEqual(result.resulting_digest, hash_bytes(PATCHED))
                self.assertTrue(result.changed)
                self.assertEqual(target_path.read_bytes(), PATCHED)
                self.assertEqual(source_path.read_bytes(), SOURCE)
                self.assertEqual(local.read_bytes(), b"local-fixture-private: invalid settings")
                journal = self.journals[target.project_id]
                write = journal.calls[-1]
                self.assertEqual(write.path, SETTINGS_PATH)
                assert write.expected is not None
                self.assertEqual(write.expected.digest, hash_bytes(DESTINATION))
                (transaction,) = journal.storage.iterdir()
                self.assertEqual((transaction / "0").read_bytes(), DESTINATION)
                self.assertEqual(stat.S_IMODE((transaction / "0").stat().st_mode), mode)
                self.assertEqual(stat.S_IMODE(target_path.stat().st_mode), mode)
                self.assertNotIn(b"fixture-private", next(transaction.glob("intent-*")).read_bytes())
                self.assertEqual(journal.publisher.pending(), ())
                for payload in (asdict(preview), asdict(result), self.audit.read_recent()):
                    self.assertNotIn("fixture-private", repr(payload))
                    self.assertNotIn("TOKEN", repr(payload))
                self.assertNotIn(preview.token, self.audit.path.read_text())
                self.assertNotIn(str(self.base), self.audit.path.read_text())
        self.assertEqual(self.portability_checks, [(self.project.id, self.checkout, SETTINGS_PATH, PATCHED)] * 3)
        self.assertNotIn(b"source-fixture-private", self.portability_checks[0][3])

    def test_unselected_allowlisted_key_preserves_its_bytes(self) -> None:
        old = b'{"spinnerTipsEnabled"\t:\ttrue, "showTurnDuration": false}\n'
        self.project_path.write_bytes(old)
        key = (KEYS[0],)
        preview = self.service.preview(
            self.project.id, replace(self.user, keys=key), replace(self.target, keys=key),
        )
        self.assertEqual(preview.changes, (PreferenceChange("showTurnDuration", False, True),))
        self.service.apply(self.project.id, preview.token)
        self.assertEqual(self.project_path.read_bytes(), old.replace(b": false", b": true"))

    def test_missing_file_and_missing_parent_use_exclusive_create(self) -> None:
        self.project_path.unlink()
        self.assertEqual(self.service.read(self.target), {})
        for parent_missing in (False, True):
            with self.subTest(parent_missing=parent_missing):
                if parent_missing:
                    self.project_path.parent.rmdir()
                preview = self.preview()
                self.assertEqual(preview.effect, "create")
                self.assertFalse(self.project_path.exists())
                self.assertEqual(self.project_path.parent.exists(), not parent_missing)
                result = self.service.apply(self.project.id, preview.token)
                expected = b'{"showTurnDuration": true, "spinnerTipsEnabled": false}\n'
                self.assertEqual(self.project_path.read_bytes(), expected)
                self.assertEqual(result.resulting_digest, hash_bytes(expected))
                write = self.journal.calls[-1]
                self.assertEqual(write.path, SETTINGS_PATH.parent if parent_missing else SETTINGS_PATH)
                self.assertIsNone(write.expected)
                self.assertEqual(stat.S_IMODE(self.project_path.stat().st_mode), 0o644 if parent_missing else 0o600)
                if parent_missing:
                    self.assertEqual(stat.S_IMODE(self.project_path.parent.stat().st_mode), 0o700)
                self.project_path.unlink()

    def test_missing_user_parent_gets_only_selected_preferences(self) -> None:
        self.project_path.write_bytes(SOURCE)
        self.user_path.unlink()
        self.user_path.parent.rmdir()
        source = replace(self.target, keys=(KEYS[1],))
        target = replace(self.user, keys=(KEYS[1],))
        preview = self.service.preview(self.project.id, source, target)
        self.assertFalse(self.user_path.parent.exists())
        self.service.apply(self.project.id, preview.token)
        self.assertEqual(self.user_path.read_bytes(), b'{"spinnerTipsEnabled": false}\n')
        self.assertEqual(list(self.user_path.parent.iterdir()), [self.user_path])
        self.assertEqual(self.portability_checks, [])
        self.assertEqual(self.project_path.read_bytes(), SOURCE)

    def test_no_change_preserves_file_and_does_not_stage_or_publish(self) -> None:
        self.project_path.write_bytes(PATCHED)
        preview = self.preview()
        self.assertEqual((preview.effect, preview.changes), ("no_change", ()))
        before = self.project_path.stat()
        result = self.service.apply(self.project.id, preview.token)
        self.assertFalse(result.changed)
        self.assertEqual(result.resulting_digest, hash_bytes(PATCHED))
        self.assertEqual(self.project_path.read_bytes(), PATCHED)
        self.assertEqual(self.project_path.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(list(self.journal.storage.iterdir()), [])
        self.assertEqual(self.journal.calls, [])
        self.assertEqual(self.portability_checks, [])
        self.assertEqual(self.audit.read_recent()[-1]["outcome"], "no_change")

    def test_rejects_malformed_duplicate_non_object_or_wrong_types_at_either_endpoint(self) -> None:
        for invalid in (
            b'{"env":"malformed-fixture-private",}', b'{"comment":true/*comment*/}', b"null", b"[]",
            b'{"showTurnDuration":true,"showTurn\\u0044uration":false}',
            b'{"nested":[{"secret-fixture-private":1,"secret-fixture-private":2}]}',
            b'{"showTurnDuration":1}', b'{"spinnerTipsEnabled":"false"}', b'{"spinnerTipsEnabled":null}',
            b'{"x":NaN}', b"\xff",
        ):
            for path, locator, original in (
                (self.user_path, self.user, SOURCE),
                (self.project_path, self.target, DESTINATION),
            ):
                with self.subTest(invalid=invalid, locator=locator):
                    path.write_bytes(invalid)
                    try:
                        for operation in (lambda: self.service.read(locator), self.preview):
                            with self.assertRaises(MutationError) as failure:
                                operation()
                            self.assertEqual(failure.exception.status, 422)
                            self.assertNotIn("fixture-private", str(failure.exception))
                    finally:
                        path.write_bytes(original)
        self.assertFalse(self.audit.path.exists())
        self.assertEqual(list(self.journal.storage.iterdir()), [])

    def test_key_and_scope_validation_precedes_reading(self) -> None:
        for invalid in ((), ("env",), (KEYS[0], KEYS[0]), (True,), ("showturnduration",)):
            bad_user = replace(self.user, keys=invalid)
            bad_target = replace(self.target, keys=invalid)
            for operation in (
                lambda: self.service.read(bad_user),
                lambda: self.service.preview(self.project.id, bad_user, self.target),
                lambda: self.service.preview(self.project.id, self.user, bad_target),
            ):
                with self.subTest(invalid=invalid, operation=operation), self.assertRaises(MutationError):
                    operation()
        for source, target, anchor in (
            (self.user, replace(self.target, keys=(KEYS[0],)), self.project.id),
            (self.target, self.target, self.project.id),
            (self.user, self.user, self.project.id),
            (self.user, self.target, uuid4()),
            (self.user, replace(self.target, harness="codex"), self.project.id),
            (replace(self.user, family="hooks"), self.target, self.project.id),
        ):
            with self.subTest(source=source, target=target, anchor=anchor), self.assertRaises(MutationError):
                self.service.preview(anchor, source, target)

    def test_missing_source_and_missing_selected_value_are_refused(self) -> None:
        self.user_path.unlink()
        with self.assertRaisesRegex(MutationError, "source settings file is missing"):
            self.preview()
        self.user_path.write_bytes(b'{"spinnerTipsEnabled":false}')
        with self.assertRaisesRegex(MutationError, "selected preference is missing"):
            self.preview()

    def test_rejects_symlink_file_or_parent_without_following(self) -> None:
        for endpoint in (self.user_path, self.project_path):
            with self.subTest(endpoint=endpoint):
                external = endpoint.with_name("outside.json")
                endpoint.rename(external)
                endpoint.symlink_to(external)
                with self.assertRaises(MutationError) as error:
                    self.preview()
                self.assertEqual(error.exception.status, 422)
                endpoint.unlink()
                external.rename(endpoint)
                original_parent = endpoint.parent.with_name("real-claude")
                endpoint.parent.rename(original_parent)
                endpoint.parent.symlink_to(original_parent, target_is_directory=True)
                with self.assertRaises(MutationError) as error:
                    self.preview()
                self.assertEqual(error.exception.status, 422)
                endpoint.parent.unlink()
                original_parent.rename(endpoint.parent)

    def test_rejects_symlink_substituted_after_preview(self) -> None:
        preview = self.preview()
        external = self.project_path.with_name("outside.json")
        self.project_path.rename(external)
        self.project_path.symlink_to(external)
        with self.assertRaises(MutationError) as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(error.exception.status, 422)
        self.assertEqual(external.read_bytes(), DESTINATION)
        self.assertEqual(self.journal.calls, [])

    def test_source_or_destination_change_stales_preview_and_consumes_token(self) -> None:
        for path, original in ((self.user_path, SOURCE), (self.project_path, DESTINATION)):
            for payload in (original + b" ", b'{"late-fixture-private":1,}'):
                with self.subTest(path=path, payload=payload):
                    preview = self.preview()
                    path.write_bytes(payload)
                    with self.assertRaises(MutationError) as error:
                        self.service.apply(self.project.id, preview.token)
                    self.assertEqual(error.exception.code, "stale_preview")
                    self.assertNotIn("fixture-private", str(error.exception))
                    path.write_bytes(original)
                    with self.assertRaises(MutationError) as replay:
                        self.service.apply(self.project.id, preview.token)
                    self.assertEqual(replay.exception.code, "stale_preview")
        self.assertEqual(self.journal.calls, [])
        self.assertNotIn("fixture-private", self.audit.path.read_text())

    def test_same_bytes_on_new_inode_and_absent_parent_replacement_stale(self) -> None:
        preview = self.preview()
        old = self.project_path.with_suffix(".old")
        self.project_path.rename(old)
        self.project_path.write_bytes(DESTINATION)
        with self.assertRaises(MutationError) as replaced:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(replaced.exception.code, "stale_preview")
        self.project_path.unlink()
        preview = self.preview()
        self.project_path.parent.rename(self.project_path.parent.with_name(".previous"))
        self.project_path.parent.mkdir()
        with self.assertRaises(MutationError) as absent:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(absent.exception.code, "stale_preview")
        self.assertFalse(self.project_path.exists())

    def test_source_edit_after_staging_leaves_candidate_and_refuses_replay(self) -> None:
        preview = self.preview()
        self.journal.on_staged = lambda: self.user_path.write_bytes(SOURCE + b" ")
        with self.assertRaises(MutationError) as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(error.exception.code, "recovery_required")
        self.assertEqual(self.journal.calls, [])
        (transaction,) = self.journal.publisher.pending()
        candidate = self.journal.storage / transaction.hex / "0"
        self.assertEqual(candidate.read_bytes(), PATCHED)
        self.assertEqual(self.project_path.read_bytes(), DESTINATION)
        with self.assertRaises(MutationError):
            self.journal.publisher.recover(transaction)
        with self.assertRaises(MutationError):
            self.transactions.confirm_published(self.project.id, self.checkout, identity(self.checkout), transaction)
        self.assertEqual(self.project_path.read_bytes(), DESTINATION)
        self.assertEqual(candidate.read_bytes(), PATCHED)

    def test_project_source_edit_after_staging_blocks_user_publication(self) -> None:
        self.project_path.write_bytes(SOURCE)
        self.user_path.write_bytes(DESTINATION)
        user_journal = self.journals[None]
        user_journal.on_staged = lambda: self.project_path.write_bytes(SOURCE + b" ")
        preview = self.service.preview(self.project.id, self.target, self.user)
        with self.assertRaises(MutationError) as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(error.exception.code, "recovery_required")
        (transaction,) = user_journal.publisher.pending()
        self.assertEqual((user_journal.storage / transaction.hex / "0").read_bytes(), PATCHED)
        self.assertEqual(self.user_path.read_bytes(), DESTINATION)
        self.assertEqual(self.portability_checks, [])

    def test_target_mode_changes_before_apply_or_during_staging(self) -> None:
        self.project_path.chmod(0o600)
        preview = self.preview()
        self.project_path.chmod(0o640)
        with self.assertRaises(MutationError) as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(error.exception.code, "stale_preview")
        self.assertEqual(list(self.journal.storage.iterdir()), [])
        preview = self.preview()
        self.journal.on_staged = lambda: self.project_path.chmod(0o604)
        with self.assertRaises(MutationError) as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(error.exception.code, "recovery_required")
        self.assertEqual(self.journal.calls, [])
        self.assertEqual(stat.S_IMODE(self.project_path.stat().st_mode), 0o604)
        self.assertEqual(self.project_path.read_bytes(), DESTINATION)

    def test_late_missing_parent_collision_retains_both_directories(self) -> None:
        self.project_path.unlink()
        self.project_path.parent.rmdir()
        outside = self.project_path.with_name("outside.json")

        def create_outside_parent() -> None:
            outside.parent.mkdir()
            outside.write_bytes(b"outside settings")

        preview = self.preview()
        self.journal.before_rename = create_outside_parent
        with self.assertRaises(MutationError) as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(error.exception.code, "recovery_required")
        self.assertEqual(outside.read_bytes(), b"outside settings")
        self.assertFalse(self.project_path.exists())
        (transaction,) = self.journal.publisher.pending()
        candidate = self.journal.storage / transaction.hex / "0" / self.project_path.name
        self.assertEqual(candidate.read_bytes(), b'{"showTurnDuration": true, "spinnerTipsEnabled": false}\n')

    def test_late_exchange_retains_outside_edit(self) -> None:
        preview = self.preview()
        edited = DESTINATION + b" "
        self.journal.before_rename = lambda: self.project_path.write_bytes(edited)
        with self.assertRaises(MutationError) as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(error.exception.code, "recovery_required")
        self.assertEqual(self.project_path.read_bytes(), PATCHED)
        (transaction,) = self.journal.publisher.pending()
        with self.assertRaises(MutationError):
            self.transactions.confirm_published(self.project.id, self.checkout, identity(self.checkout), transaction)
        self.assertEqual((self.journal.storage / transaction.hex / "0").read_bytes(), edited)

    def test_git_policy_rejection_is_checked_before_staging_and_before_publication(self) -> None:
        def reject() -> None:
            raise MutationError("Git policy fixture-private", 422)

        preview = self.preview()
        self.on_verify_project = reject
        with self.assertRaises(MutationError) as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(error.exception.status, 422)
        self.assertNotIn("fixture-private", str(error.exception))
        self.assertEqual(list(self.journal.storage.iterdir()), [])
        self.on_verify_project = None
        self.journal.on_staged = lambda: setattr(self, "on_verify_project", reject)
        preview = self.preview()
        with self.assertRaises(MutationError) as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(error.exception.code, "recovery_required")
        self.assertNotIn("fixture-private", str(error.exception))
        self.assertEqual(self.journal.calls, [])
        self.assertEqual(self.project_path.read_bytes(), DESTINATION)
        self.assertEqual(self.portability_checks, [(self.project.id, self.checkout, SETTINGS_PATH, PATCHED)] * 5)

    def test_anchor_expiry_and_single_use(self) -> None:
        preview = self.preview()
        with self.assertRaises(MutationError) as mismatch:
            self.service.apply(uuid4(), preview.token)
        self.assertEqual(mismatch.exception.code, "stale_preview")
        self.service.apply(self.project.id, preview.token)
        with self.assertRaises(MutationError) as replay:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(replay.exception.code, "stale_preview")
        expiring = self.preview()
        self.assertEqual(expiring.expires_at - self.now, timedelta(minutes=5))
        self.now = expiring.expires_at
        with self.assertRaises(MutationError) as expired:
            self.service.apply(self.project.id, expiring.token)
        self.assertEqual(expired.exception.code, "stale_preview")
        self.assertEqual(len(self.journal.calls), 1)

    def test_publisher_refusals_are_redacted_and_audited(self) -> None:
        for status, code, message in (
            (409, "collision", "The settings destination is occupied."),
            (503, None, "Settings could not be safely published."),
        ):
            with self.subTest(code=code):
                self.journal.error = MutationError("publisher-fixture-private", status, code=code)
                preview = self.preview()
                with self.assertRaises(MutationError) as error:
                    self.service.apply(self.project.id, preview.token)
                self.assertEqual((error.exception.status, error.exception.code, str(error.exception)), (status, code, message))
                self.assertEqual(self.audit.read_recent()[-1]["outcome"], "failed")
                self.assertNotIn("fixture-private", self.audit.path.read_text())
        self.assertEqual(self.project_path.read_bytes(), DESTINATION)

    def test_failure_after_publication_can_be_confirmed_without_republishing(self) -> None:
        def fail() -> None:
            raise OSError("journal-fixture-private")

        preview = self.preview()
        self.journal.after_rename = fail
        with self.assertRaises(MutationError) as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual((error.exception.status, error.exception.code), (409, "recovery_required"))
        self.assertNotIn("fixture-private", str(error.exception))
        self.assertEqual(self.project_path.read_bytes(), PATCHED)
        self.assertEqual(self.audit.read_recent()[-1]["outcome"], "failed")
        (transaction,) = self.journal.publisher.pending()
        self.user_path.write_bytes(SOURCE + b" ")
        with self.assertRaises(MutationError):
            self.journal.publisher.recover(transaction)
        with self.assertRaises(MutationError):
            self.journal.publisher.recover(
                transaction, confirm_published=frozenset({PurePosixPath("other")}), purpose="copy_preferences",
            )
        self.transactions.confirm_published(self.project.id, self.checkout, identity(self.checkout), transaction)
        self.assertEqual(self.journal.publisher.pending(), ())
        self.assertEqual(self.project_path.read_bytes(), PATCHED)
        self.assertEqual((self.journal.storage / transaction.hex / "0").read_bytes(), DESTINATION)
