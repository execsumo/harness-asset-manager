from __future__ import annotations

import hashlib
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

from harness_asset_manager.application.projects.contracts import (
    SINGLE_FILE_NAME,
    RevisionFile,
)
from harness_asset_manager.application.projects.revisions import (
    RevisionIntegrityError,
    RevisionStore,
    RevisionStoreError,
    snapshot_digest,
)

_VECTORS = Path(__file__).resolve().parents[1] / "fixtures" / "projects" / "digest-v1.json"


class ProjectRevisionTests(unittest.TestCase):
    def setUp(self) -> None:
        local_data = self.enterContext(TemporaryDirectory())
        self.data_dir = Path(local_data) / "data"
        self.store = RevisionStore(self.data_dir)
        self.files = (RevisionFile(SINGLE_FILE_NAME, b"\x00\xff\r\n", False),)

    def test_round_trip_matches_golden_frames(self) -> None:
        for vector in json.loads(_VECTORS.read_bytes()):
            with self.subTest(vector=vector["name"]):
                files = tuple(
                    RevisionFile(entry["name"], bytes.fromhex(entry["hex"]), entry["executable"])
                    for entry in vector["files"]
                )
                digest = self.store.put(reversed(files), expected_digest=vector["digest"])
                self.assertEqual(digest, vector["digest"])
                self.assertEqual((self.store.root / digest[7:]).read_bytes().hex(), vector["frameHex"])
                self.assertEqual(
                    RevisionStore(self.data_dir).get(digest),
                    tuple(sorted(files, key=lambda file: file.name.encode("utf-8"))),
                )

    def test_source_and_rendered_snapshots_keep_exact_bytes_and_executable_bit(self) -> None:
        source = (RevisionFile(SINGLE_FILE_NAME, b"\x00\xff\r\n", False),)
        rendered = (RevisionFile(SINGLE_FILE_NAME, b"\x00\xff\n", True),)
        source_digest = self.store.put(source)
        installed_digest = self.store.put(rendered)
        self.assertNotEqual(source_digest, installed_digest)
        self.assertEqual(self.store.get(source_digest), source)
        self.assertEqual(self.store.get(installed_digest), rendered)
        self.assertNotEqual(installed_digest, snapshot_digest((RevisionFile(SINGLE_FILE_NAME, b"\x00\xff\n", False),)))
        self.assertEqual(self.store.put(rendered), installed_digest)
        self.assertEqual(len(list(self.store.root.iterdir())), 2)

    def test_absence_and_inconsistent_bytes_are_distinct(self) -> None:
        digest = snapshot_digest(self.files)
        self.assertIsNone(self.store.get(digest))
        self.assertFalse(self.store.root.exists())
        with self.assertRaises(RevisionIntegrityError):
            self.store.put(self.files, expected_digest="sha256:" + "1" * 64)
        self.assertFalse(self.store.root.exists())
        self.store.put(self.files)
        path = self.store.root / digest[7:]
        original = path.read_bytes()
        path.chmod(0o600)
        corrupted = original[:-1] + bytes((original[-1] ^ 1,))
        path.write_bytes(corrupted)
        with self.assertRaises(RevisionIntegrityError):
            self.store.get(digest)
        with self.assertRaises(RevisionIntegrityError):
            self.store.put(self.files)
        self.assertEqual(path.read_bytes(), corrupted)

    def test_digest_valid_blob_must_also_have_supported_canonical_frame(self) -> None:
        vector = json.loads(_VECTORS.read_bytes())[0]
        canonical = bytes.fromhex(vector["frameHex"])
        self.store.root.mkdir(parents=True)
        for malformed in (b"invalid format", canonical[:-1], canonical + b"extra"):
            digest = hashlib.sha256(malformed).hexdigest()
            (self.store.root / digest).write_bytes(malformed)
            with self.subTest(malformed=malformed), self.assertRaises(RevisionIntegrityError):
                self.store.get("sha256:" + digest)

    def test_invalid_or_colliding_names_are_rejected_before_storage(self) -> None:
        names = (
            ("/abs",), ("../file",), ("assets//bytes",), ("assets/./bytes",),
            ("\\windows",), (".GiT/config",), ("file\x00",), ("drive:file",),
            ("invalid\udcff",), ("control\u0085",), ("thing.",), ("foo", "foo"), ("foo", "foo/bar"),
            ("foo/a", "FOO/b"), ("café/a", "cafe\u0301/b"),
        )
        for case in names:
            with self.subTest(names=case), self.assertRaises(ValueError):
                self.store.put(RevisionFile(name, b"", False) for name in case)
        self.assertFalse(self.store.root.exists())
        valid = (RevisionFile(".hidden/café data", b"", False), RevisionFile(".hidden/readme", b"", True))
        self.assertEqual(self.store.get(self.store.put(valid)), valid)

    def test_invalid_digest_and_unsafe_objects(self) -> None:
        with self.assertRaises(ValueError):
            self.store.get("sha256:../secret")
        digest = self.store.put(self.files)
        object_path = self.store.root / digest[7:]
        outside = self.data_dir / "outside"
        object_path.rename(outside)
        object_path.symlink_to(outside)
        with self.assertRaises(RevisionStoreError):
            self.store.get(digest)
        with self.assertRaises(RevisionStoreError):
            self.store.put(self.files)
        self.assertTrue(object_path.is_symlink())
        self.assertTrue(outside.is_file())

    def test_concurrent_same_digest_publication_keeps_one_object(self) -> None:
        ready = Barrier(4, timeout=10)
        link = os.link

        def synchronized_link(*args, **kwargs) -> None:
            ready.wait()
            link(*args, **kwargs)

        def store_once() -> str:
            return RevisionStore(self.data_dir).put(self.files)

        with patch("harness_asset_manager.application.projects.revisions.os.link", side_effect=synchronized_link):
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: store_once(), range(4)))
        digest = snapshot_digest(self.files)
        self.assertEqual(results, [digest] * 4)
        self.assertEqual(list(self.store.root.iterdir()), [self.store.root / digest[7:]])
        self.assertEqual(self.store.get(digest), self.files)
