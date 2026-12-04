from __future__ import annotations

import os
import unittest
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from uuid import uuid4

from harness_asset_manager.application.mutation_audit import MutationAuditJournal
from harness_asset_manager.application.projects.contracts import (
    ObjectExpectation,
    Publication,
    RevisionFile,
    probe_file,
    revision_digest,
)
from harness_asset_manager.application.projects.preferences import (
    PreferenceChange,
    PreferenceLocator,
    PreferencePreview,
    ProjectPreferencesService,
    StagedPreference,
)
from harness_asset_manager.application.projects.registry import (
    FileIdentity,
    ProjectRegistry,
    open_directory,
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


class StubPublisher:
    """Simulates the protocol in temporary fixtures only."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ObjectExpectation | None]] = []
        self.outcome: Publication | None = None
        self.error: Exception | None = None

    def publish(
        self, *, parent_fd: int, target_name: str, staging_fd: int, staged_name: str,
        staged: ObjectExpectation, expected: ObjectExpectation | None,
    ) -> Publication:
        self.calls.append((target_name, expected))
        if self.error is not None:
            raise self.error
        if self.outcome is not None:
            return self.outcome
        target = PurePosixPath(target_name)
        if target_name == "settings.json":
            observed = probe_file(parent_fd, target, max_bytes=1024 * 1024)
            assert (observed.stamp if observed else None) == expected
            candidate = probe_file(staging_fd, PurePosixPath(staged_name), max_bytes=1024 * 1024)
            assert candidate is not None and candidate.stamp == staged
        else:
            assert target_name == ".claude" and expected is None
            assert not any(name == target_name for name in os.listdir(parent_fd))
        os.rename(staged_name, target_name, src_dir_fd=staging_fd, dst_dir_fd=parent_fd)
        return Publication("published", None)


class FixtureStager:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.calls = 0
        self.on_stage: Callable[[], None] | None = None
        self.close_error: MutationError | None = None
        self.publications: list[Publication | None] = []

    @contextmanager
    def stage(
        self, *, destination: PreferenceLocator, root_fd: int, relative_path: PurePosixPath,
        parent_identity: FileIdentity | None, expected: ObjectExpectation | None, content: bytes,
    ) -> Iterator[StagedPreference]:
        self.calls += 1
        with TemporaryDirectory(dir=self.directory) as temporary, open_directory(Path(temporary)) as staging_fd:
            staged = Path(temporary) / "candidate"
            if parent_identity is None:
                assert expected is None
                staged.mkdir()
                (staged / relative_path.name).write_bytes(content)
                digest = revision_digest([RevisionFile(relative_path.name, content, False)])
                yield from self._prepared(root_fd, relative_path.parts[0], staging_fd, staged, digest)
            else:
                staged.write_bytes(content)
                parent_fd = os.open(
                    relative_path.parts[0], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd,
                )
                try:
                    assert FileIdentity.from_stat(os.fstat(parent_fd)) == parent_identity
                    yield from self._prepared(parent_fd, relative_path.name, staging_fd, staged, hash_bytes(content))
                finally:
                    os.close(parent_fd)

    def _prepared(
        self, parent_fd: int, target: str, staging_fd: int, staged: Path, digest: str,
    ) -> Iterator[StagedPreference]:
        prepared = StagedPreference(
            parent_fd, target, staging_fd, staged.name, ObjectExpectation(FileIdentity.from_stat(staged.stat()), digest),
        )
        if self.on_stage is not None:
            self.on_stage()
        try:
            yield prepared
        finally:
            self.publications.append(prepared.publication)
            if self.close_error is not None:
                raise self.close_error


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
        self.publisher = StubPublisher()
        self.stager = FixtureStager(self.base)
        self.service = ProjectPreferencesService(
            self.registry, kernel, publisher=self.publisher, stager=self.stager, audit=self.audit, now=lambda: self.now,
        )
        self.user_path.write_bytes(SOURCE)
        self.project_path.write_bytes(DESTINATION)

    def preview(self) -> PreferencePreview:
        return self.service.preview(self.project.id, self.user, self.target)

    def test_both_directions_preserve_every_unselected_byte_and_redact_outputs(self) -> None:
        for source, source_path, target, target_path in (
            (self.user, self.user_path, self.target, self.project_path),
            (self.target, self.project_path, self.user, self.user_path),
        ):
            with self.subTest(target=target):
                source_path.write_bytes(SOURCE)
                target_path.write_bytes(DESTINATION)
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
                name, expected = self.publisher.calls[-1]
                self.assertEqual(name, "settings.json")
                assert expected is not None
                self.assertEqual(expected.digest, hash_bytes(DESTINATION))
                for payload in (asdict(preview), asdict(result), self.audit.read_recent()):
                    self.assertNotIn("fixture-private", repr(payload))
                    self.assertNotIn("TOKEN", repr(payload))
                self.assertNotIn(preview.token, self.audit.path.read_text())
                self.assertNotIn(str(self.base), self.audit.path.read_text())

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
                name = ".claude" if parent_missing else "settings.json"
                self.assertEqual(self.publisher.calls[-1], (name, None))
                self.project_path.unlink()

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
        self.assertEqual(self.stager.calls, 0)
        self.assertEqual(self.publisher.calls, [])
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
        self.assertEqual(self.stager.calls, 0)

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
        self.assertEqual(self.publisher.calls, [])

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
        self.assertEqual(self.publisher.calls, [])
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

    def test_changes_during_stage_detected_before_publish(self) -> None:
        preview = self.preview()
        self.stager.on_stage = lambda: self.user_path.write_bytes(SOURCE + b" ")
        with self.assertRaises(MutationError) as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(error.exception.code, "stale_preview")
        self.assertEqual(self.publisher.calls, [])
        self.assertEqual(self.stager.publications, [None])
        self.assertEqual(self.project_path.read_bytes(), DESTINATION)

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
        self.assertEqual(len(self.publisher.calls), 1)

    def test_publisher_outcomes_are_mapped_and_failure_details_are_redacted(self) -> None:
        for outcome, code in (("collision", "collision"), ("conflict", "recovery_required")):
            with self.subTest(outcome=outcome):
                self.publisher.outcome = Publication(outcome, "retained-fixture-private")
                preview = self.preview()
                with self.assertRaises(MutationError) as error:
                    self.service.apply(self.project.id, preview.token)
                self.assertEqual((error.exception.status, error.exception.code), (409, code))
                self.assertNotIn("fixture-private", str(error.exception))
                self.assertEqual(self.stager.publications[-1], self.publisher.outcome)
        self.publisher.error = MutationError("publisher-fixture-private", 503)
        preview = self.preview()
        with self.assertRaisesRegex(MutationError, "^Settings could not be safely published\\.$") as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual(error.exception.status, 503)
        self.assertEqual(self.audit.read_recent()[-1]["outcome"], "failed")
        self.assertNotIn("fixture-private", self.audit.path.read_text())
        self.assertEqual(self.project_path.read_bytes(), DESTINATION)

    def test_failure_after_publication_reports_recovery(self) -> None:
        preview = self.preview()
        self.stager.close_error = MutationError("journal-fixture-private", 503)
        with self.assertRaises(MutationError) as error:
            self.service.apply(self.project.id, preview.token)
        self.assertEqual((error.exception.status, error.exception.code), (409, "recovery_required"))
        self.assertNotIn("fixture-private", str(error.exception))
        self.assertEqual(self.project_path.read_bytes(), PATCHED)
        self.assertEqual(self.audit.read_recent()[-1]["outcome"], "failed")
