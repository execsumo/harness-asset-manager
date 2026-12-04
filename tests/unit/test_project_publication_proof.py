"""Bounded native filesystem experiments. Production routes never invoke these."""
from __future__ import annotations

import ctypes
import errno
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from harness_asset_manager.application.projects.registry import open_directory


def native_rename(
    source_fd: int, source: str, target_fd: int, target: str, *, exchange: bool,
) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename = libc.renameatx_np
        flags = 2 if exchange else 4  # RENAME_SWAP / RENAME_EXCL
    elif sys.platform == "linux":
        rename = libc.renameat2
        flags = 2 if exchange else 1  # RENAME_EXCHANGE / RENAME_NOREPLACE
    else:
        raise NotImplementedError
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(source_fd, os.fsencode(source), target_fd, os.fsencode(target), flags):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "no native primitive in this experiment")
class ProjectPublicationProofTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.stage = self.directory / "staging"
        self.stage.mkdir()
        self.live = self.directory / "live"
        self.live.mkdir()

    def publish(self, *, exchange: bool) -> None:
        with open_directory(self.stage) as stage_fd, open_directory(self.live) as live_fd:
            native_rename(stage_fd, "entry", live_fd, "entry", exchange=exchange)

    def test_no_clobber_retains_external_file_and_staged_file(self) -> None:
        staged = self.stage / "entry"
        live = self.live / "entry"
        staged.write_bytes(b"candidate")
        self.assertFalse(live.exists())
        live.write_bytes(b"external after preview")
        with self.assertRaises(OSError) as collision:
            self.publish(exchange=False)
        self.assertEqual(collision.exception.errno, errno.EEXIST)
        self.assertEqual(live.read_bytes(), b"external after preview")
        self.assertEqual(staged.read_bytes(), b"candidate")
        live.unlink()
        self.publish(exchange=False)
        self.assertEqual(live.read_bytes(), b"candidate")
        self.assertFalse(staged.exists())

    def test_exchange_retains_displaced_external_edit_even_after_verification(self) -> None:
        staged = self.stage / "entry"
        live = self.live / "entry"
        live.write_bytes(b"previewed bytes")
        expected = live.read_bytes()
        staged.write_bytes(b"candidate")
        external = self.live / "external.tmp"
        external.write_bytes(b"external after final check")
        external.replace(live)
        with live.open("ab") as editor:
            self.publish(exchange=True)
            self.assertNotEqual(staged.read_bytes(), expected)
            self.assertEqual(live.read_bytes(), b"candidate")
            self.assertEqual(staged.read_bytes(), b"external after final check")
            editor.write(b" and after exchange")
            editor.flush()
            self.assertEqual(staged.read_bytes(), b"external after final check and after exchange")

    def test_native_directory_collision_and_exchange_retain_both_packages(self) -> None:
        staged, live = self.stage / "entry", self.live / "entry"
        staged.mkdir()
        live.mkdir()
        (staged / "candidate.bin").write_bytes(b"\x00\xff")
        (live / "editor.bin").write_bytes(b"edited")
        with self.assertRaises(OSError) as collision:
            self.publish(exchange=False)
        self.assertEqual(collision.exception.errno, errno.EEXIST)
        self.publish(exchange=True)
        self.assertEqual((live / "candidate.bin").read_bytes(), b"\x00\xff")
        self.assertEqual((staged / "editor.bin").read_bytes(), b"edited")

    def test_exchange_retains_a_late_symlink_without_writing_through_it(self) -> None:
        staged = self.stage / "entry"
        live = self.live / "entry"
        outside = self.directory / "outside"
        staged.write_bytes(b"candidate")
        outside.write_bytes(b"unrelated")
        live.symlink_to(outside)
        self.publish(exchange=True)
        self.assertTrue(staged.is_symlink())
        self.assertEqual(staged.readlink(), outside)
        self.assertEqual(live.read_bytes(), b"candidate")
        self.assertEqual(outside.read_bytes(), b"unrelated")

    def test_descriptor_anchors_publication_but_does_not_pin_the_parent_name(self) -> None:
        staged = self.stage / "entry"
        staged.write_bytes(b"candidate")
        detached = self.live.with_name("detached")
        with open_directory(self.stage) as stage_fd, open_directory(self.live) as live_fd:
            self.live.rename(detached)
            self.live.mkdir()
            (self.live / "entry").write_bytes(b"replacement directory")
            native_rename(stage_fd, "entry", live_fd, "entry", exchange=False)
        self.assertEqual((self.live / "entry").read_bytes(), b"replacement directory")
        self.assertEqual((detached / "entry").read_bytes(), b"candidate")

    def test_process_exit_leaves_observable_names_around_exchange(self) -> None:
        # Child exit exercises namespace state only. This is not a recovery
        # implementation or a power-loss durability test.
        script = """
import os
import subprocess
import sys
from pathlib import Path
from harness_asset_manager.application.projects.registry import open_directory
from tests.unit.test_project_publication_proof import native_rename

root = Path(sys.argv[1])
boundary = sys.argv[2]
with (root / "stage" / "entry").open("xb") as staged:
    staged.write(b"candidate")
    staged.flush()
    os.fsync(staged.fileno())
with open_directory(root / "stage") as stage_fd, open_directory(root / "live") as live_fd:
    os.fsync(stage_fd)
    if boundary == "staged":
        os._exit(86)
    native_rename(stage_fd, "entry", live_fd, "entry", exchange=True)
    if boundary == "exchanged":
        os._exit(86)
    os.fsync(live_fd)
    os.fsync(stage_fd)
    os._exit(86)
"""
        for boundary in ("staged", "exchanged", "parent_fsync"):
            with self.subTest(boundary=boundary):
                root = self.directory / boundary
                (root / "stage").mkdir(parents=True)
                (root / "live").mkdir()
                live = root / "live" / "entry"
                live.write_bytes(b"external")
                result = subprocess.run(
                    [sys.executable, "-c", script, str(root), boundary],
                    capture_output=True, timeout=10,
                )
                self.assertEqual(result.returncode, 86, result.stderr)
                displaced = root / "stage" / "entry"
                expected = (b"external", b"candidate") if boundary == "staged" else (b"candidate", b"external")
                self.assertEqual((live.read_bytes(), displaced.read_bytes()), expected)
