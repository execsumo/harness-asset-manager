from __future__ import annotations

import hashlib
import json
import os
import subprocess
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pydantic import ValidationError

from harness_asset_manager.api.schemas.projects import (
    AssetPreview,
    AssetPreviewRequest,
    PreferencePreview,
    PreferencePreviewRequest,
    ProjectAssetsInventory,
    ProjectPreferencesInventory,
    ProjectRegistryResponse,
)
from harness_asset_manager.application.projects.contracts import (
    RevisionFile,
    probe_file,
    revision_digest,
)
from harness_asset_manager.application.projects.registry import (
    ProjectRegistry,
    registry_path,
)
from harness_asset_manager.errors import MutationError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "projects"


def git(root: Path, *args: str) -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
        env=env, check=True, capture_output=True, timeout=10,
    )


def file_snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in root.rglob("*") if path.is_file() and not path.is_symlink()
    }


@unittest.skipUnless(os.open in os.supports_dir_fd, "requires descriptor-relative file APIs")
class ProjectRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "repo"
        self.root.mkdir()
        git(self.root, "init", "-q", "--initial-branch=main")
        git(self.root, "commit", "--allow-empty", "-qm", "fixture")
        self.assertFalse((self.base / "state").exists())
        self.path = registry_path(self.base / "state", self.base / "store")
        assert self.path is not None
        self.registry = ProjectRegistry(self.path)

    def test_registration_alias_linked_worktree_and_user_bytes(self) -> None:
        linked = self.base / "linked worktree"
        git(self.root, "worktree", "add", "-qb", "other", str(linked))
        alias = self.base / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        user = self.base / "store"
        user.mkdir()
        (user / "settings.json").write_bytes(b'{"harnesses":{}}\n')
        before = [file_snapshot(path) for path in (self.root, linked, user)]

        self.assertEqual(self.registry.list(), [])
        self.assertFalse(self.path.parent.exists())
        with patch.dict(os.environ, {"GIT_DIR": str(self.base / "other-dir"), "GIT_WORK_TREE": "/"}):
            project, created = self.registry.register(str(self.root), "Main", ("claude",))
        self.assertTrue(created)
        duplicate, created = self.registry.register(str(alias), "Alias", ("codex",))
        self.assertEqual(duplicate, project)
        self.assertFalse(created)
        other, _ = self.registry.register(str(linked), "Linked", ("codex",))
        self.assertNotEqual(project.id, other.id)
        self.assertNotEqual(project.identity.git_dir, other.identity.git_dir)

        with self.assertRaises(MutationError) as disabled:
            with self.registry.open_checkout(project.id, "codex", "skills"):
                self.fail("Disabled target opened")
        self.assertEqual(disabled.exception.status, 422)
        updated = self.registry.update(project.id, "Renamed", ("claude", "codex"))
        with self.registry.open_checkout(updated.id, "codex", "skills") as fd:
            self.assertEqual(os.fstat(fd).st_ino, self.root.stat().st_ino)
        self.assertEqual(ProjectRegistry(self.path).get(other.id), other)
        self.registry.unregister(project.id)
        with self.assertRaises(MutationError) as missing:
            self.registry.get(project.id)
        self.assertEqual(missing.exception.status, 404)
        self.assertEqual([file_snapshot(path) for path in (self.root, linked, user)], before)

    def test_missing_and_replaced_root_require_explicit_registration(self) -> None:
        project, _ = self.registry.register(str(self.root), "Main", ("claude",))
        moved = self.root.with_name("moved")
        self.root.rename(moved)
        self.assertEqual(self.registry.status(project), "missing")
        with self.assertRaises(MutationError) as relocated:
            self.registry.register(str(moved), "Moved", ())
        self.assertEqual(relocated.exception.status, 409)
        self.root.symlink_to(moved, target_is_directory=True)
        self.assertEqual(self.registry.status(project), "replaced")
        self.root.unlink()
        self.root.mkdir()
        git(self.root, "init", "-q")
        self.assertEqual(self.registry.status(project), "replaced")
        with self.assertRaises(MutationError) as replaced:
            self.registry.register(str(self.root), "Other", ("claude",))
        self.assertEqual(replaced.exception.status, 409)
        with self.assertRaises(MutationError) as refused:
            with self.registry.open_checkout(project.id, "claude", "skills"):
                self.fail("Replacement checkout opened")
        self.assertEqual(refused.exception.status, 409)
        self.registry.unregister(project.id)
        replacement, _ = self.registry.register(str(self.root), "Other", ())
        self.assertNotEqual(project.id, replacement.id)

    def test_invalid_boundary_and_registry_overlap(self) -> None:
        nested = self.root / "dir"
        nested.mkdir()
        symlink_marker = self.base / "symlink-marker"
        symlink_marker.mkdir()
        (symlink_marker / ".git").symlink_to(self.root / ".git", target_is_directory=True)
        for value, harnesses in [
            (str(nested), ()), (str(symlink_marker), ()), ("relative", ()),
            (str(self.root), ("pi",)), (str(self.root), ("claude", "claude")),
        ]:
            with self.subTest(value=value, harnesses=harnesses), self.assertRaises(MutationError) as invalid:
                self.registry.register(value, "Invalid", harnesses)
            self.assertEqual(invalid.exception.status, 422)
        with self.assertRaises(MutationError):
            ProjectRegistry(self.root / "state" / "project-registry.json").register(str(self.root), "Main", ())
        self.assertFalse(self.path.parent.exists())
        self.assertFalse((self.root / "state").exists())
        local_path = registry_path(self.root, self.root)
        assert local_path is not None
        self.assertFalse(local_path.is_relative_to(self.root))

    def test_registry_keeps_its_location_when_the_portable_store_changes(self) -> None:
        default_store = self.base / "default"
        custom_store = self.base / "custom"
        before = registry_path(default_store, default_store, default_store)
        after = registry_path(default_store, custom_store, default_store)
        self.assertEqual(before, self.base / "default-local" / "project-registry.json")
        self.assertEqual(after, before)
        self.assertIsNone(registry_path(default_store, self.base, default_store))

    def test_registry_rejects_storage_symlinks(self) -> None:
        self.path.parent.mkdir()
        victim = self.root / "untouched"
        victim.write_bytes(b"fixture")
        lock = self.path.with_suffix(".lock")
        for link in (lambda: lock.symlink_to(victim), lambda: os.link(victim, lock)):
            link()
            with self.assertRaises(MutationError) as rejected:
                self.registry.register(str(self.root), "Main", ())
            self.assertEqual(rejected.exception.status, 503)
            self.assertEqual(victim.read_bytes(), b"fixture")
            self.assertFalse(self.path.exists())
            lock.unlink()

    def test_two_writers_register_same_checkout_once(self) -> None:
        def register(_):
            return ProjectRegistry(self.path).register(str(self.root), "Main", ("claude",))

        # Running descriptor and Git identity checks concurrently exercises the
        # lock around the authoritative registry load/decision/write.
        with ThreadPoolExecutor(max_workers=2) as executor:
            first, second = executor.map(register, range(2))
        self.assertEqual(first[0], second[0])
        self.assertEqual(sorted([first[1], second[1]]), [False, True])

    def test_read_only_probe_rejects_links_and_nested_checkouts(self) -> None:
        project, _ = self.registry.register(str(self.root), "Main", ("claude",))
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "settings.json").write_bytes(b"{}")
        (self.root / "linked").symlink_to(outside, target_is_directory=True)
        (self.root / "file-link").symlink_to(outside / "settings.json")
        (self.root / "hard-source").write_bytes(b"fixture")
        os.link(self.root / "hard-source", self.root / "hard-link")
        (self.root / "nested").mkdir()
        (self.root / "nested" / ".git").write_text("gitdir: ignored")
        (self.root / "nested" / "file").write_bytes(b"fixture")
        (self.root / "safe").write_bytes(b"\x00\xff")
        with self.registry.open_checkout(project.id, "claude", "configs") as fd:
            self.assertIsNone(probe_file(fd, PurePosixPath("missing/file"), max_bytes=8))
            result = probe_file(fd, PurePosixPath("safe"), max_bytes=2)
            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.content, b"\x00\xff")
            self.assertEqual(result.stamp.digest, "sha256:" + hashlib.sha256(result.content).hexdigest())
            for path in ("linked/settings.json", "file-link", "hard-link", "nested/file", ".git/HEAD", ".GIT/HEAD", "../safe"):
                with self.subTest(path=path), self.assertRaises(MutationError) as refused:
                    probe_file(fd, PurePosixPath(path), max_bytes=20)
                self.assertEqual(refused.exception.status, 422)
            with self.assertRaises(MutationError):
                probe_file(fd, PurePosixPath("safe"), max_bytes=1)


class ProjectSharedContractTests(unittest.TestCase):
    def test_golden_digest_frames(self) -> None:
        for vector in json.loads((FIXTURES / "digest-v1.json").read_bytes()):
            files = [
                RevisionFile(entry["name"], bytes.fromhex(entry["hex"]), entry["executable"])
                for entry in vector["files"]
            ]
            self.assertEqual(revision_digest(files), vector["digest"])
            self.assertEqual(revision_digest(reversed(files)), vector["digest"])
            self.assertEqual(
                "sha256:" + hashlib.sha256(bytes.fromhex(vector["frameHex"])).hexdigest(), vector["digest"],
            )

    def test_shared_mock_matches_operation_models(self) -> None:
        mock = json.loads((FIXTURES / "mock-responses.json").read_bytes())
        for key, model in [
            ("registry", ProjectRegistryResponse),
            ("pinnedInventory", ProjectAssetsInventory),
            ("changedInventory", ProjectAssetsInventory),
            ("installPreviewRequest", AssetPreviewRequest),
            ("installPreview", AssetPreview),
            ("preferencePreviewRequest", PreferencePreviewRequest),
            ("preferencePreview", PreferencePreview),
        ]:
            with self.subTest(key=key):
                model.model_validate(mock[key])
        self.assertEqual(mock["staleApply"]["status"], 409)
        self.assertEqual(mock["staleApply"]["body"]["code"], "stale_preview")


    def test_preference_contract_has_only_distinct_keys_and_strict_booleans(self) -> None:
        mock = json.loads((FIXTURES / "mock-responses.json").read_bytes())
        destination = mock["preferencePreview"]["destination"]
        inventory = {
            "scope": destination["scope"], "family": "configs", "harness": "claude",
            "recoveryRequired": False,
        }
        ProjectPreferencesInventory.model_validate({**inventory, "values": {"showTurnDuration": False}})
        for values in ({"showTurnDuration": None}, {"showTurnDuration": 1}, {"env": False}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                ProjectPreferencesInventory.model_validate({**inventory, "values": values})
        with self.assertRaises(ValidationError):
            PreferencePreview.model_validate({
                **mock["preferencePreview"],
                "destination": {**destination, "keys": ["showTurnDuration", "showTurnDuration"]},
            })
