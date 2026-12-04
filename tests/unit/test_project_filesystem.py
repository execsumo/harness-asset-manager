from __future__ import annotations

import errno
import hashlib
import stat
import subprocess
import sys
import unittest
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import patch

from harness_asset_manager.application.projects import filesystem
from harness_asset_manager.application.projects.contracts import (
    ObjectExpectation,
    RevisionFile,
    revision_digest,
)
from harness_asset_manager.application.projects.filesystem import (
    JournaledPublisher,
    Write,
)
from harness_asset_manager.application.projects.registry import FileIdentity
from harness_asset_manager.errors import MutationError


def identity(path: Path) -> FileIdentity:
    return FileIdentity.from_stat(path.lstat())


def stamp(path: Path) -> ObjectExpectation:
    return ObjectExpectation(identity(path), "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest())


def fixture(root: Path) -> tuple[Path, Path, JournaledPublisher]:
    checkout, storage = root / "checkout", root / "recovery"
    checkout.mkdir()
    storage.mkdir(mode=0o700)
    return checkout, storage, JournaledPublisher(checkout, identity(checkout), storage, identity(storage))


_CRASH_SCRIPT = """
import os
import sys
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from harness_asset_manager.application.projects import filesystem
from harness_asset_manager.application.projects.filesystem import JournaledPublisher, Write
from tests.unit.test_project_filesystem import identity, stamp

root, storage, boundary = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
journal = JournaledPublisher(root, identity(root), storage, identity(storage))
rename = filesystem._NativeRename.__call__
write = filesystem._write

def rename_then_exit(self, source_fd, source, target_fd, target, *, exchange):
    if boundary == "intent_file_synced" and target.startswith("intent-"):
        os._exit(86)
    if boundary == "intent_durable" and target == "payload":
        os._exit(86)
    if boundary == "payload_synced" and target == "lockfile":
        os._exit(86)
    rename(self, source_fd, source, target_fd, target, exchange=exchange)
    if boundary == "intent_named" and target.startswith("intent-"):
        os._exit(86)
    if boundary == target + "_renamed":
        os._exit(86)

def write_then_exit(fd, name, content, mode=0o600):
    if boundary == "before_complete" and name == "complete":
        os._exit(86)
    write(fd, name, content, mode)
    if boundary == "complete_file_synced" and name == "complete":
        os._exit(86)

with patch.object(filesystem._NativeRename, "__call__", rename_then_exit), patch.object(
    filesystem, "_write", write_then_exit,
):
    journal.apply((
        Write(PurePosixPath("payload"), identity(root), stamp(root / "payload"), b"new payload"),
        Write(PurePosixPath("lockfile"), identity(root), stamp(root / "lockfile"), b"new lockfile"),
    ))
"""


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires native guarded rename")
class ProjectFilesystemTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.checkout, self.storage, self.publisher = fixture(self.base)
        self.restart = JournaledPublisher(
            self.checkout, identity(self.checkout), self.storage, identity(self.storage),
        )
        self.parent = self.checkout / "assets"
        self.parent.mkdir()
        self.live = self.parent / "payload"
        self.relative = PurePosixPath("assets/payload")

    def plan(self, expected: ObjectExpectation | None = None) -> Write:
        return Write(self.relative, identity(self.parent), expected, b"candidate")

    def pending_tx(self) -> Path:
        (transaction,) = self.publisher.pending()
        return self.storage / transaction.hex

    def assert_conflict(self, write: Write) -> None:
        with self.assertRaises(MutationError) as failure:
            self.publisher.apply((write,))
        self.assertEqual(failure.exception.code, "recovery_required")

    def before_or_after_rename(self, action, *, after: bool = False):
        original = filesystem._NativeRename.__call__

        def intercepted(rename, src, source, dst, target, *, exchange):
            if target == "payload" and not after:
                action()
            original(rename, src, source, dst, target, exchange=exchange)
            if target == "payload" and after:
                action()

        return patch.object(filesystem._NativeRename, "__call__", intercepted)

    def test_exclusive_create_and_restart_status_do_not_create_state(self) -> None:
        self.assertEqual(self.publisher.pending(), ())
        self.assertEqual(list(self.storage.iterdir()), [])
        transaction = self.publisher.apply((self.plan(),))
        self.assertEqual(self.live.read_bytes(), b"candidate")
        self.assertEqual(stat.S_IMODE(self.live.stat().st_mode), 0o600)
        self.assertFalse((self.storage / transaction.hex / "0").exists())
        self.assertEqual(self.restart.pending(), ())
        self.restart.recover(transaction)
        self.assertEqual(self.live.read_bytes(), b"candidate")

    def test_exclusive_create_keeps_late_destination_and_candidate(self) -> None:
        with self.before_or_after_rename(lambda: self.live.write_bytes(b"outside")):
            self.assert_conflict(self.plan())
        tx = self.pending_tx()
        self.assertEqual(self.live.read_bytes(), b"outside")
        self.assertEqual((tx / "0").read_bytes(), b"candidate")
        (transaction,) = self.restart.pending()
        with self.assertRaises(MutationError):
            self.restart.recover(transaction)
        self.assertEqual(self.live.read_bytes(), b"outside")
        self.assertEqual((tx / "0").read_bytes(), b"candidate")

    def test_exchange_retains_inode_and_subsequent_open_handle_edits(self) -> None:
        self.live.write_bytes(b"before")
        before = stamp(self.live)
        with self.live.open("ab", buffering=0) as editor:
            transaction = self.publisher.apply((self.plan(before),))
            editor.write(b"+late")
        retained = self.storage / transaction.hex / "0"
        self.assertEqual(identity(retained), before.identity)
        self.assertEqual(retained.read_bytes(), b"before+late")
        self.assertEqual(self.live.read_bytes(), b"candidate")
        self.assertEqual(self.restart.pending(), ())

    def test_exchange_detects_late_replacement_and_retains_it(self) -> None:
        self.live.write_bytes(b"original")
        before = stamp(self.live)
        external = self.parent / "external"
        external.write_bytes(b"outside edit")
        outside_identity = identity(external)
        with self.before_or_after_rename(lambda: external.replace(self.live)):
            self.assert_conflict(self.plan(before))
        retained = self.pending_tx() / "0"
        self.assertEqual(identity(retained), outside_identity)
        self.assertEqual(retained.read_bytes(), b"outside edit")
        self.assertEqual(self.live.read_bytes(), b"candidate")

    def test_exchange_preserves_late_symlink_without_following_it(self) -> None:
        self.live.write_bytes(b"original")
        before = stamp(self.live)
        outside = self.base / "unrelated"
        outside.write_bytes(b"outside the checkout")
        link = self.parent / "editor-link"
        link.symlink_to(outside)
        with self.before_or_after_rename(lambda: link.replace(self.live)):
            self.assert_conflict(self.plan(before))
        self.assertEqual((self.pending_tx() / "0").readlink(), outside)
        self.assertEqual(outside.read_bytes(), b"outside the checkout")
        self.assertEqual(self.live.read_bytes(), b"candidate")

    def test_preview_stamps_check_identity_digest_and_mode(self) -> None:
        self.live.write_bytes(b"original")
        self.live.chmod(0o644)
        before = stamp(self.live)
        plan = Write(self.relative, identity(self.parent), before, b"candidate", 0o644, expected_mode=0o644)
        # FileIdentity for the previewed object stays available through all cases.
        original = self.parent / "original"
        self.live.rename(original)
        self.live.write_bytes(b"original")
        for modification in ("identity", "digest", "mode"):
            with self.subTest(modification=modification), self.assertRaises(MutationError) as failure:
                self.publisher.apply((plan,))
            self.assertEqual(failure.exception.code, "stale_preview")
            self.assertEqual(self.publisher.pending(), ())
            if modification == "identity":
                original.replace(self.live)
                self.live.write_bytes(b"outside")
            elif modification == "digest":
                self.live.write_bytes(b"original")
                self.live.chmod(0o600)
        self.assertEqual(self.live.read_bytes(), b"original")

    def test_directory_create_and_exchange(self) -> None:
        first = (
            RevisionFile("SKILL.md", b"original", False),
            RevisionFile("bin/run", b"original executable", True),
        )
        second = (RevisionFile("SKILL.md", b"replacement", False),)
        parent = identity(self.parent)
        self.publisher.apply((Write(self.relative, parent, None, first),))
        expected = ObjectExpectation(identity(self.live), revision_digest(first))
        transaction = self.publisher.apply((Write(self.relative, parent, expected, second, 0o755),))
        retained = self.storage / transaction.hex / "0"
        self.assertEqual(identity(retained), expected.identity)
        self.assertEqual((retained / "bin/run").read_bytes(), b"original executable")
        self.assertEqual(stat.S_IMODE((retained / "bin/run").stat().st_mode), 0o755)
        self.assertEqual((self.live / "SKILL.md").read_bytes(), b"replacement")

    def test_unsupported_native_operation_never_attempts_target_rename(self) -> None:
        self.live.write_bytes(b"before")
        plan = self.plan(stamp(self.live))
        original = filesystem._NativeRename.__call__
        attempts: list[str] = []

        def unsupported(rename, src, source, dst, target, *, exchange):
            attempts.append(target)
            if exchange:
                raise OSError(errno.ENOTSUP, "unsupported exchange")
            original(rename, src, source, dst, target, exchange=exchange)

        with patch.object(filesystem._NativeRename, "__call__", unsupported), self.assertRaises(MutationError) as error:
            self.publisher.apply((plan,))
        self.assertEqual(error.exception.status, 422)
        self.assertNotIn("payload", attempts)
        self.assertEqual(self.live.read_bytes(), b"before")

    def test_unsupported_platform_creates_no_transaction(self) -> None:
        plan = self.plan()
        with patch.object(sys, "platform", "unsupported"), self.assertRaises(MutationError) as error:
            self.publisher.apply((plan,))
        self.assertEqual(error.exception.status, 422)
        self.assertFalse(self.live.exists())
        self.assertEqual(list(self.storage.iterdir()), [])

    def test_parent_replacement_before_publication_leaves_stage_reachable(self) -> None:
        write = self.plan()
        old = self.parent.with_name("detached")
        original = filesystem._write

        def detach_after_staging(fd, name, content, mode=0o600):
            original(fd, name, content, mode)
            if name == "intent.tmp":
                self.parent.rename(old)
                self.parent.mkdir()
                self.live.write_bytes(b"replacement parent")

        with patch.object(filesystem, "_write", detach_after_staging):
            self.assert_conflict(write)
        self.assertFalse((old / "payload").exists())
        self.assertEqual(self.live.read_bytes(), b"replacement parent")
        self.assertEqual((self.pending_tx() / "0").read_bytes(), b"candidate")

    def test_parent_replacement_immediately_after_rename_keeps_both_versions(self) -> None:
        self.live.write_bytes(b"before")
        before = stamp(self.live)
        old = self.parent.with_name("detached")

        def detach():
            self.parent.rename(old)
            self.parent.mkdir()
            self.live.write_bytes(b"replacement parent")

        with self.before_or_after_rename(detach, after=True):
            self.assert_conflict(self.plan(before))
        self.assertEqual(self.live.read_bytes(), b"replacement parent")
        self.assertEqual((old / "payload").read_bytes(), b"candidate")
        self.assertEqual((self.pending_tx() / "0").read_bytes(), b"before")
        (transaction,) = self.restart.pending()
        with self.assertRaises(MutationError):
            self.restart.recover(transaction)
        self.assertEqual(self.live.read_bytes(), b"replacement parent")

    def test_replaced_storage_anchor_is_rejected(self) -> None:
        original = self.storage.with_name("detached-store")
        self.storage.rename(original)
        self.storage.mkdir(mode=0o700)
        with self.assertRaises(MutationError):
            self.publisher.apply((self.plan(),))
        self.assertEqual(list(self.storage.iterdir()), [])
        self.assertEqual(list(original.iterdir()), [])
        self.assertFalse(self.live.exists())

    def test_storage_detached_during_exchange_keeps_displaced_bytes(self) -> None:
        self.live.write_bytes(b"before")
        before = stamp(self.live)
        detached = self.storage.with_name("detached-recovery")

        def replace_storage():
            self.storage.rename(detached)
            self.storage.mkdir(mode=0o700)

        with self.before_or_after_rename(replace_storage, after=True):
            self.assert_conflict(self.plan(before))
        (transaction,) = detached.iterdir()
        self.assertEqual((transaction / "0").read_bytes(), b"before")
        self.assertEqual(self.live.read_bytes(), b"candidate")
        self.assertEqual(list(self.storage.iterdir()), [])
        with self.assertRaises(MutationError):
            self.restart.pending()

    def test_cross_device_storage_is_rejected_before_staging(self) -> None:
        root = identity(self.checkout)
        storage = identity(self.storage)
        other_device = FileIdentity(root.device + 1, storage.inode, storage.birth_ns)
        with self.assertRaises(MutationError) as error:
            JournaledPublisher(self.checkout, root, self.storage, other_device)
        self.assertEqual(error.exception.status, 422)
        self.assertEqual(list(self.storage.iterdir()), [])
        self.assertFalse(self.live.exists())

    def test_storage_inside_scope_is_reserved_from_publication(self) -> None:
        storage = self.parent / "recovery"
        storage.mkdir(mode=0o700)
        publisher = JournaledPublisher(self.checkout, identity(self.checkout), storage, identity(storage))
        with self.assertRaises(ValueError):
            publisher.apply((Write(PurePosixPath("assets"), identity(self.checkout), None, b"candidate"),))
        with self.assertRaises(ValueError):
            publisher.apply((Write(PurePosixPath("assets/recovery/item"), identity(storage), None, b"candidate"),))
        self.assertEqual(list(storage.iterdir()), [])
        publisher.apply((self.plan(),))
        self.assertEqual(self.live.read_bytes(), b"candidate")

    def test_nested_git_marker_prevents_publication(self) -> None:
        (self.parent / ".git").write_text("gitdir: /not-opened\n")
        with self.assertRaises(MutationError) as error:
            self.publisher.apply((self.plan(),))
        self.assertEqual(error.exception.status, 422)
        self.assertEqual(self.publisher.pending(), ())
        self.assertFalse(self.live.exists())

    def interrupted(self, boundary: str) -> tuple[Path, Path, JournaledPublisher]:
        directory = self.base / boundary
        directory.mkdir()
        root, storage, restart = fixture(directory)
        (root / "payload").write_bytes(b"old payload")
        (root / "lockfile").write_bytes(b"old lockfile")
        result = subprocess.run(
            [sys.executable, "-c", _CRASH_SCRIPT, str(root), str(storage), boundary],
            capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 86, result.stderr.decode())
        return root, storage, restart

    def test_restart_only_advances_known_payload_then_lockfile(self) -> None:
        boundaries = (
            ("intent_named", b"old payload", b"old lockfile"),
            ("intent_durable", b"old payload", b"old lockfile"),
            ("payload_renamed", b"new payload", b"old lockfile"),
            ("payload_synced", b"new payload", b"old lockfile"),
            ("lockfile_renamed", b"new payload", b"new lockfile"),
            ("before_complete", b"new payload", b"new lockfile"),
        )
        for boundary, payload_before, lockfile_before in boundaries:
            with self.subTest(boundary=boundary):
                root, storage, restart = self.interrupted(boundary)
                (transaction,) = restart.pending()
                self.assertEqual((root / "payload").read_bytes(), payload_before)
                self.assertEqual((root / "lockfile").read_bytes(), lockfile_before)
                restart.recover(transaction)
                restart.recover(transaction)
                self.assertEqual((root / "payload").read_bytes(), b"new payload")
                self.assertEqual((root / "lockfile").read_bytes(), b"new lockfile")
                self.assertEqual((storage / transaction.hex / "0").read_bytes(), b"old payload")
                self.assertEqual((storage / transaction.hex / "1").read_bytes(), b"old lockfile")
                self.assertEqual(restart.pending(), ())

    def test_restart_stops_on_live_or_displaced_edits_and_corrupt_intent(self) -> None:
        for case, boundary in enumerate(("payload_renamed", "payload_synced", "intent_durable")):
            with self.subTest(boundary=boundary):
                root, storage, restart = self.interrupted(boundary)
                (transaction,) = restart.pending()
                tx = storage / transaction.hex
                edited = (root / "payload", tx / "0", next(tx.glob("intent-*")))[case]
                edited.write_bytes(b"unknown outside edit")
                with self.assertRaises(MutationError) as failure:
                    restart.recover(transaction)
                self.assertEqual(failure.exception.code, "recovery_required")
                self.assertEqual(edited.read_bytes(), b"unknown outside edit")
                self.assertEqual((root / "lockfile").read_bytes(), b"old lockfile")
                self.assertEqual((tx / "1").read_bytes(), b"new lockfile")
                self.assertEqual(restart.pending(), (transaction,))

    def test_restart_exchange_preserves_an_edit_after_its_final_check(self) -> None:
        root, storage, restart = self.interrupted("payload_synced")
        (transaction,) = restart.pending()
        lockfile = root / "lockfile"
        original = filesystem._NativeRename.__call__

        def edit_then_exchange(rename, src, source, dst, target, *, exchange):
            if target == "lockfile":
                lockfile.write_bytes(b"late lockfile edit")
            original(rename, src, source, dst, target, exchange=exchange)

        with (
            patch.object(filesystem._NativeRename, "__call__", edit_then_exchange),
            self.assertRaises(MutationError) as error,
        ):
            restart.recover(transaction)
        self.assertEqual(error.exception.code, "recovery_required")
        tx = storage / transaction.hex
        self.assertEqual(lockfile.read_bytes(), b"new lockfile")
        self.assertEqual((tx / "1").read_bytes(), b"late lockfile edit")
        with self.assertRaises(MutationError):
            restart.recover(transaction)
        self.assertEqual((tx / "1").read_bytes(), b"late lockfile edit")

    def test_restart_retains_uncommitted_intent_and_skips_completed_intent(self) -> None:
        root, storage, restart = self.interrupted("intent_file_synced")
        (transaction,) = restart.pending()
        with self.assertRaises(MutationError):
            restart.recover(transaction)
        self.assertEqual((root / "payload").read_bytes(), b"old payload")
        self.assertEqual((storage / transaction.hex / "0").read_bytes(), b"new payload")
        self.assertTrue((storage / transaction.hex / "intent.tmp").exists())

        root, storage, restart = self.interrupted("complete_file_synced")
        self.assertEqual(restart.pending(), ())
        (tx,) = storage.iterdir()
        self.assertEqual((root / "payload").read_bytes(), b"new payload")
        self.assertEqual((tx / "0").read_bytes(), b"old payload")
