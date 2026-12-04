from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from unittest.mock import patch

from harness_asset_manager.application.projects.git_portability import (
    GitCandidate,
    git_portability_fingerprint,
    validate_git_portability,
)
from harness_asset_manager.errors import MutationError


def candidate(name: str, content: bytes = b"example\n", *, executable: bool = False) -> GitCandidate:
    return GitCandidate(PurePosixPath(name), content, executable)


class ProjectGitPortabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        home = self.base / "home"
        home.mkdir()
        environment = patch.dict(os.environ, {"HOME": str(home), "XDG_CONFIG_HOME": str(home)})
        environment.start()
        self.addCleanup(environment.stop)
        self.root = self.base / "checkout"
        self.root.mkdir()
        self.git("init", "-q", "--initial-branch=main")
        self.git("config", "core.filemode", "true")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args: str, stdin: bytes | None = None) -> bytes:
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1")
        return subprocess.run(
            ["git", "-C", str(self.root), "-c", "user.name=Fixture",
             "-c", "user.email=fixture@example.invalid", *args],
            env=env, input=stdin, capture_output=True, check=True, timeout=10,
        ).stdout

    def write(self, name: str, content: bytes, mode: int = 0o644) -> Path:
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(content)
        path.chmod(mode)
        return path

    def assert_blocked(self, reason: str, *candidates: GitCandidate) -> None:
        with self.assertRaisesRegex(MutationError, reason) as error:
            validate_git_portability(self.root, iter(candidates))
        self.assertEqual(error.exception.code, "git_not_portable")
        self.assertNotIn(str(self.root), str(error.exception))

    def test_fingerprint_detects_branch_and_index_changes(self) -> None:
        path = PurePosixPath(".claude/skills/test")
        files = (candidate(str(path / "SKILL.md")), candidate(".harnessam.lock.json"))
        initial = git_portability_fingerprint(self.root, path, files)
        self.assertEqual(git_portability_fingerprint(self.root, path, files), initial)
        self.git("symbolic-ref", "HEAD", "refs/heads/another")
        changed_branch = git_portability_fingerprint(self.root, path, files)
        self.assertNotEqual(changed_branch, initial)
        self.write("tracked", b"unrelated index edit\n")
        self.git("add", "tracked")
        self.assertNotEqual(git_portability_fingerprint(self.root, path, files), changed_branch)

    def test_replacement_refuses_unsupported_index_entries_absent_from_candidate(self) -> None:
        path = PurePosixPath(".claude/skills/test")
        self.write(str(path / "external"), b"placeholder")
        (self.root / path / "external").unlink()
        (self.root / path / "external").symlink_to("/path-not-followed")
        self.git("add", "--", str(path / "external"))
        with self.assertRaisesRegex(MutationError, "non-regular"):
            git_portability_fingerprint(self.root, path, (candidate(str(path / "SKILL.md")),))

    def test_stage_and_clone_exact_files_and_execute_modes(self) -> None:
        files = [
            candidate(".claude/skills/test/SKILL.md"),
            candidate(".claude/skills/test/literal[1].bin", b"\x00\x01\xff\r\n"),
            candidate(".claude/skills/test/notes"),
            candidate(".claude/skills/test/run.sh", b"#!/bin/sh\nexit 0\n", executable=True),
            candidate(".claude/settings.json", b'{"example":true}\n'),
            candidate(".harnessam.lock.json", b'{"schemaVersion":1,"installs":[]}\n'),
        ]
        self.write(".gitattributes", b"*.md text eol=lf\n*.sh text eol=lf\n*.json text eol=lf\n*.bin binary\n")
        self.git("add", ".gitattributes")
        index = self.root / ".git/index"
        before = (index.read_bytes(), index.stat().st_mtime_ns)
        validate_git_portability(self.root, iter(files))
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)
        self.assertFalse((self.root / ".git/index.lock").exists())
        self.assertFalse((self.root / ".claude").exists())

        for file in files:
            self.write(file.path.as_posix(), file.content, 0o755 if file.executable else 0o644)
        self.git("add", "--", ".claude", ".harnessam.lock.json")
        records = self.git("ls-files", "--stage", "-z").split(b"\0")
        for file in files:
            name = file.path.as_posix()
            mode = b"100755" if file.executable else b"100644"
            self.assertTrue(any(record.startswith(mode + b" ") and record.endswith(b"\t" + name.encode())
                                for record in records))
            self.assertEqual(self.git("show", f":{name}"), file.content)
        self.git("commit", "-qm", "track portable files")
        clone = self.base / "clone"
        self.git("clone", "-q", "--config", "core.autocrlf=false", ".", str(clone))
        for file in files:
            path = clone / file.path
            self.assertEqual(path.read_bytes(), file.content)
            self.assertEqual(bool(path.stat().st_mode & 0o100), file.executable)

        # Explicit LF stays identical under a materially different clone config.
        # Git's binary macro protects the CRLF-containing resource as well.
        crlf_clone = self.base / "crlf-clone"
        self.git("clone", "-q", "--config", "core.autocrlf=true", ".", str(crlf_clone))
        protected = [file for file in files if file.path.suffix]
        for file in protected:
            self.assertEqual((crlf_clone / file.path).read_bytes(), file.content)
        self.assertEqual((crlf_clone / ".claude/skills/test/notes").read_bytes(), b"example\r\n")
        self.git("config", "core.autocrlf", "true")
        validate_git_portability(self.root, (file for file in protected if file.path.suffix != ".bin"))

    def test_ignored_tracked_file_remains_trackable(self) -> None:
        self.write(".claude/settings.json", b"{}\n")
        self.git("add", ".claude/settings.json")
        self.write(".gitignore", b".claude/\n.harnessam.lock.json\n")
        validate_git_portability(self.root, [candidate(".claude/settings.json")])
        self.assert_blocked("untracked and ignored", candidate(".claude/skills/test/SKILL.md"))
        self.assert_blocked("untracked and ignored", candidate(".harnessam.lock.json"))
        self.write(".claude/settings.json", b'{"example":true}\n')
        self.git("add", "-u", "--", ".claude/settings.json")
        self.assertEqual(self.git("show", ":.claude/settings.json"), b'{"example":true}\n')

    def test_global_excludes_and_literal_ignore_paths(self) -> None:
        excludes = self.base / "excludes"
        excludes.write_bytes(b"*.local\n!allow.local\ninternal\n")
        self.git("config", "--global", "core.excludesFile", str(excludes))
        self.assert_blocked("untracked and ignored", candidate("secret.local"))
        validate_git_portability(self.root, [candidate("allow.local"), candidate("literal[1]")])

    def test_existing_and_proposed_case_and_unicode_aliases(self) -> None:
        blob = self.git("hash-object", "-w", "--stdin", stdin=b"x").strip().decode()
        self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},Tools/run")
        self.assert_blocked("indexed path by case", candidate("tools/run"))
        self.assert_blocked("indexed path by case", candidate("tools/other"))
        self.write("untracked/Cafe\u0301", b"x")
        self.assert_blocked("worktree path by case or Unicode", candidate("untracked/Café"))
        self.assert_blocked("outside Unicode NFC", candidate("new/Cafe\u0301"))
        self.assert_blocked("case or Unicode collision", candidate("pkg/Sharp/one"), candidate("pkg/sharp/two"))
        self.assert_blocked("overlaps another destination", candidate("one"), candidate("one/two"))

    def test_gitlinks_conflicts_and_excluded_index_flags(self) -> None:
        self.git("commit", "--allow-empty", "-qm", "root")
        head = self.git("rev-parse", "HEAD").strip().decode()
        self.git("update-index", "--add", "--cacheinfo", f"160000,{head},external")
        self.assert_blocked("Git submodule", candidate("external/tool"))
        blob = self.git("hash-object", "-w", "--stdin", stdin=b"one").strip()
        self.git("update-index", "--index-info", stdin=b"100644 " + blob + b" 1\tconflict\n")
        self.assert_blocked("unmerged Git index entry", candidate("conflict"))
        self.write("skipped", b"one")
        self.git("add", "skipped")
        self.git("update-index", "--skip-worktree", "skipped")
        self.assert_blocked("unsupported Git index entry", candidate("skipped"))

    def test_rejects_worktree_and_cached_content_transformations(self) -> None:
        self.write(".gitattributes", b"*.txt text eol=lf\n")
        self.git("add", ".gitattributes")
        validate_git_portability(self.root, [candidate("f.txt")])
        self.assert_blocked("line-ending conversion", candidate("f.txt", b"one\r\n"))
        for rule in (b"filter=unset", b"working-tree-encoding=unspecified", b"ident"):
            with self.subTest(rule=rule):
                self.write(".gitattributes", b"*.txt " + rule + b"\n")
                self.assert_blocked("filter, encoding, or ident", candidate("f.txt"))
        self.write(".gitattributes", b"*.txt text eol=crlf\n")
        self.git("add", ".gitattributes")
        self.write(".gitattributes", b"*.txt text eol=lf\n")
        self.assert_blocked("line-ending conversion", candidate("f.txt"))
        self.write(".gitattributes", b"")
        self.git("add", ".gitattributes")
        self.git("config", "core.autocrlf", "input")
        self.assert_blocked("line-ending conversion", candidate("f.txt"))
        self.write(".gitattributes", b"*.txt text eol=lf\n")
        self.assert_blocked("line-ending conversion", candidate("f.txt"))
        self.git("config", "core.autocrlf", "OFF")
        validate_git_portability(self.root, [candidate("f.txt")])

    def test_repo_local_attributes_cannot_mask_an_indexed_rule(self) -> None:
        self.write(".gitattributes", b"sample text eol=crlf\n")
        self.git("add", ".gitattributes")
        self.write(".git/info/attributes", b"sample text eol=lf\n")
        self.assert_blocked("can mask versioned rules", candidate("sample"))

    def test_actual_global_attributes_are_checked(self) -> None:
        attributes = self.base / "attributes"
        attributes.write_bytes(b"sample ident\n")
        self.git("config", "--global", "core.attributesFile", str(attributes))
        self.assert_blocked("filter, encoding, or ident", candidate("sample"))

    def test_no_execution_or_inherited_git_override(self) -> None:
        marker = self.base / "executed"
        script = self.write("git-helper", f'#!/bin/sh\n: > "{marker}"\n'.encode(), 0o755)
        self.git("config", "core.fsmonitor", str(script))
        self.git("config", "filter.fixture.clean", str(script))
        self.git("config", "filter.fixture.required", "true")
        self.write(".gitattributes", b"filtered filter=fixture\n")
        with patch.dict(os.environ, {
            "GIT_DIR": str(self.base / "bad-git-dir"),
            "GIT_INDEX_FILE": str(self.base / "bad-index"),
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.autocrlf", "GIT_CONFIG_VALUE_0": "true",
            "GIT_TRACE": str(self.base / "trace"),
        }):
            validate_git_portability(self.root, [candidate("plain")])
            self.assert_blocked("filter, encoding, or ident", candidate("filtered"))
        self.assertFalse(marker.exists())
        self.assertFalse((self.base / "trace").exists())
        self.assertFalse((self.base / "bad-index").exists())

    def test_filemode_false_requires_already_correct_index_modes(self) -> None:
        self.write("run", b"one", 0o755)
        self.git("add", "run")
        self.git("config", "core.filemode", "false")
        validate_git_portability(self.root, [candidate("plain"), candidate("run", executable=True)])
        self.assert_blocked("execute bit", candidate("new-run", executable=True))
        self.assert_blocked("execute bit", candidate("run"))

    def test_linked_worktree_uses_its_own_index_with_an_occupied_lock(self) -> None:
        self.git("commit", "--allow-empty", "-qm", "root")
        linked = self.base / "linked"
        self.git("worktree", "add", "-qb", "linked", str(linked))
        self.root = linked
        self.write("tracked", b"one")
        self.git("add", "tracked")
        self.write(".gitignore", b"tracked\n")
        lock = Path(os.fsdecode(self.git("rev-parse", "--path-format=absolute", "--git-path", "index.lock").strip()))
        lock.write_bytes(b"held by another process")
        validate_git_portability(linked, [candidate("tracked")])
        self.assertEqual(lock.read_bytes(), b"held by another process")

    def test_policy_files_nested_repositories_and_sparse_checkouts(self) -> None:
        self.assert_blocked("checkout-relative file paths", candidate("../escape"))
        self.assert_blocked("checkout-relative file paths", candidate("pkg/.gitattributes"))
        self.assert_blocked("checkout-relative file paths", candidate("pkg/.g\u200cit/payload"))
        nested = self.root / "nested"
        nested.mkdir()
        (nested / ".git").mkdir()
        self.assert_blocked("nested checkout", candidate("nested/file"))
        self.git("config", "core.sparseCheckout", "true")
        self.assert_blocked("Sparse checkouts", candidate("outside"))
