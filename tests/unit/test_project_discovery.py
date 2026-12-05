from __future__ import annotations

import os
import stat
import subprocess
import unicodedata
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from harness_asset_manager.api.schemas.projects import (
    AssetLocator,
    ProjectScope,
    UserScope,
)
from harness_asset_manager.application.projects.contracts import (
    RevisionFile,
    probe_file,
    revision_digest,
)
from harness_asset_manager.application.projects.discovery import (
    AssetFamily,
    AssetPin,
    ProjectAssetDiscovery,
    SourceObservation,
)
from harness_asset_manager.application.projects.registry import ProjectRegistry
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import ProjectHarness

_SKILL = b"---\nname: demo\ndescription: Fixture skill\n---\n\nUse this skill.\n"
_AGENT = b"---\nname: demo\ndescription: Fixture agent\n---\n\nReview this project.\n"


def _git(root: Path, *args: str) -> bytes:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", *args],
        env=env, check=True, capture_output=True, timeout=10,
    ).stdout


def _tree_bytes(root: Path) -> dict[str, tuple[int, bytes]]:
    result = {}
    for path in root.rglob("*"):
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            data = os.fsencode(os.readlink(path))
        elif stat.S_ISREG(mode):
            data = path.read_bytes()
        else:
            data = b""
        result[path.relative_to(root).as_posix()] = (mode, data)
    return result


@unittest.skipUnless(os.scandir in os.supports_fd, "requires POSIX descriptor-relative reads")
class ProjectDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.registry = ProjectRegistry(self.base / "state" / "project-registry.json")
        self.discovery = ProjectAssetDiscovery(self.registry)
        self.root = self._repo("repo")
        self.project, _ = self.registry.register(str(self.root), "Fixture", ("claude", "codex"))

    def _repo(self, name: str) -> Path:
        path = self.base / name
        path.mkdir(parents=True)
        _git(path, "init", "-q")
        _git(path, "commit", "--allow-empty", "-qm", "fixture")
        return path

    def _write(self, name: str, data: bytes, *, root: Path | None = None) -> Path:
        path = (root or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def _scan(self, family: AssetFamily = "skills", harness: ProjectHarness = "claude"):
        return self.discovery.scan(self.project.id, harness, family)

    def test_same_slug_stays_distinct_and_scan_preserves_checkout_registry_and_user_bytes(self) -> None:
        other_root = self._repo("other")
        other, _ = self.registry.register(str(other_root), "Other", ("claude", "codex"))
        for root in (self.root, other_root):
            for target in (".claude", ".agents"):
                self._write(f"{target}/skills/demo/SKILL.md", _SKILL, root=root)
        self._write("store/skills/demo/SKILL.md", _SKILL, root=self.base)
        self._write(".claude/skills/another/SKILL.md", b"Additional plain Markdown.\n")
        self._write(".claude/settings.json", b'{"secret":"fixture placeholder"}')
        self._write(".codex/skills/ignored/SKILL.md", _SKILL)
        before = _tree_bytes(self.base)

        user = AssetLocator(scope=UserScope(kind="user"), harness="claude", family="skills", slug="demo")
        identities = {(user.scope.kind, None, user.harness, user.family, user.slug)}
        for project_id in (self.project.id, other.id):
            for harness in ("claude", "codex"):
                result = self.discovery.scan(project_id, harness, "skills")
                self.assertEqual(result.issues, ())
                self.assertEqual([item.locator.slug for item in result.items], (
                    ["another", "demo"] if (project_id, harness) == (self.project.id, "claude") else ["demo"]
                ))
                item = result.items[-1]
                self.assertEqual(item.local_status, "unmanaged")
                expected_parent = ".claude" if harness == "claude" else ".agents"
                self.assertEqual(item.relative_path, f"{expected_parent}/skills/demo")
                locator = AssetLocator(
                    scope=ProjectScope(kind="project", projectId=item.locator.project_id),
                    harness=item.locator.harness, family=item.locator.family, slug=item.locator.slug,
                )
                identities.add((locator.scope.kind, item.locator.project_id, locator.harness, locator.family, locator.slug))
        self.assertEqual(len(identities), 5)
        self.assertEqual(_tree_bytes(self.base), before)

    def test_reports_frontmatter_descriptions_read_only(self) -> None:
        self._write(".claude/skills/demo/SKILL.md", _SKILL)
        self._write(".claude/agents/demo.md", _AGENT)
        self._write(".claude/commands/wrapped.md", b"---\ndescription: >\n  Folded\n  command text\n---\nbody\n")
        self._write(".claude/commands/plain.md", b"No frontmatter at all.\n")
        self._write(".claude/skills/long/SKILL.md", b"---\nname: long\ndescription: " + b"x" * 2000 + b"\n---\nbody\n")
        before = _tree_bytes(self.base)

        skills = {item.locator.slug: item for item in self._scan("skills").items}
        self.assertEqual(skills["demo"].description, "Fixture skill")
        self.assertEqual(len(skills["long"].description or ""), 1024)
        self.assertEqual(self._scan("agents").items[0].description, "Fixture agent")
        commands = {item.locator.slug: item for item in self._scan("slash_commands").items}
        self.assertEqual(commands["wrapped"].description, "Folded command text")
        self.assertIsNone(commands["plain"].description)
        self.assertEqual(_tree_bytes(self.base), before)

    def test_revision_digest_includes_all_package_files_and_git_executable_bit(self) -> None:
        self._write(".claude/skills/demo/SKILL.md", _SKILL)
        blob = self._write(".claude/skills/demo/assets/blob.bin", b"\0\xff\r\n")
        script = self._write(".claude/skills/demo/scripts/run", b"#!/bin/sh\ntouch should-not-exist\n")
        script.chmod(0o755)
        before = _tree_bytes(self.base)

        item, = self._scan().items
        expected = revision_digest([
            RevisionFile("SKILL.md", _SKILL, False),
            RevisionFile("assets/blob.bin", blob.read_bytes(), False),
            RevisionFile("scripts/run", script.read_bytes(), True),
        ])
        self.assertEqual(item.digest, expected)
        self.assertEqual(_tree_bytes(self.base), before)

        script.chmod(0o644)
        updated, = self._scan().items
        self.assertNotEqual(updated.digest, expected)

    def test_single_file_digest_and_claude_invocation_collisions(self) -> None:
        self._write(".claude/agents/demo.md", _AGENT)
        command = b"---\ndescription: Fixture command\n---\nUse @private.md without loading it.\n"
        self._write(".claude/commands/demo.md", command)
        self._write(".claude/commands/custom.md", b"Use !`touch should-not-exist` as literal data.\n")
        self._write(".claude/commands/nested/demo.md", command)
        self._write(".claude/skills/demo/SKILL.md", _SKILL.replace(b"name: demo", b"name: custom"))
        self._write(".claude/skills/demo-two/SKILL.md", _SKILL.replace(b"name: demo", b"name: custom"))
        self._write(".agents/skills/demo/SKILL.md", _SKILL)
        before = _tree_bytes(self.base)

        for family in ("skills", "slash_commands"):
            result = self._scan(family)
            self.assertEqual([item.local_status for item in result.items], ["collision", "collision"])
            self.assertEqual(result, self._scan(family))
        commands = {item.locator.slug: item for item in self._scan("slash_commands").items}
        self.assertEqual(commands["demo"].digest, revision_digest([RevisionFile("content", command, False)]))
        agent, = self._scan("agents").items
        self.assertEqual(agent.digest, revision_digest([RevisionFile("content", _AGENT, False)]))
        self.assertEqual(agent.local_status, "unmanaged")
        self.assertEqual(self._scan("skills", "codex").items[0].local_status, "unmanaged")
        self.assertEqual(_tree_bytes(self.base), before)

    def test_local_pin_comparison_and_independent_source_status(self) -> None:
        path = self._write(".claude/skills/demo/SKILL.md", _SKILL)
        current, = self._scan().items
        pin = AssetPin(uuid4(), "sha256:" + "1" * 64, current.digest or "")
        source = SourceObservation("update_available", "sha256:" + "2" * 64)
        pins = {"demo": pin, "absent": pin}
        result = self.discovery.scan(self.project.id, "claude", "skills", pins=pins)
        self.assertEqual([item.local_status for item in result.items], ["missing", "pinned"])
        self.assertTrue(all(item.source.status == "unmapped" for item in result.items))
        self.assertEqual([item.pin for item in result.items], [pin, pin])

        path.write_bytes(_SKILL + b"Edited instructions.\n")
        result = self.discovery.scan(
            self.project.id, "claude", "skills", pins=pins,
            sources={"demo": source, "absent": SourceObservation("unavailable")},
        )
        missing, edited = result.items
        self.assertEqual((missing.local_status, missing.source.status), ("missing", "unavailable"))
        self.assertEqual((edited.local_status, edited.source), ("modified", source))
        self.assertEqual(edited.pin, pin)

    def test_symlinked_ancestors_and_asset_members_are_rejected_without_reads(self) -> None:
        self._write("external/skills/demo/SKILL.md", _SKILL, root=self.base)
        (self.root / ".claude").symlink_to(self.base / "external", target_is_directory=True)
        result = self._scan()
        self.assertEqual(result.items, ())
        self.assertEqual([issue.relative_path for issue in result.issues], [".claude/commands", ".claude/skills"])

        (self.root / ".claude").unlink()
        self._write(".claude/skills/package/SKILL.md", _SKILL)
        (self.root / ".claude/skills/link").symlink_to(self.base / "external/skills/demo", target_is_directory=True)
        (self.root / ".claude/skills/package/reference.txt").symlink_to(self.base / "external/skills/demo/SKILL.md")
        self._write(".claude/agents/real.md", _AGENT)
        (self.root / ".claude/agents/link.md").symlink_to(self.root / ".claude/agents/real.md")
        os.link(self.root / ".claude/agents/real.md", self.root / ".claude/agents/hard.md")
        os.mkfifo(self.root / ".claude/agents/pipe.md")
        before = _tree_bytes(self.base)

        self.assertEqual([item.local_status for item in self._scan().items], ["invalid", "invalid"])
        self.assertEqual([item.local_status for item in self._scan("agents").items], ["invalid"] * 4)
        self.assertEqual(_tree_bytes(self.base), before)

        moved = self.root.rename(self.base / "replaced")
        self.root.symlink_to(moved, target_is_directory=True)
        with self.assertRaises(MutationError) as blocked:
            self._scan()
        self.assertEqual(blocked.exception.status, 409)

    def test_nested_repositories_and_initialized_or_absent_gitlinks_are_rejected(self) -> None:
        nested = self._repo("repo/.claude/skills/nested")
        self._write("SKILL.md", _SKILL, root=nested)
        self._write(".claude/skills/embedded/SKILL.md", _SKILL)
        self._write(".claude/skills/embedded/vendor/.git", b"gitdir: /invalid\n")
        self._write(".claude/skills/submodule/SKILL.md", _SKILL)
        self._write(".claude/skills/leaf/SKILL.md", _SKILL)
        revision = _git(nested, "rev-parse", "HEAD").decode().strip()
        for path in (
            ".claude/skills/submodule", ".claude/skills/absent",
            ".claude/skills/leaf/vendor", ".agents",
        ):
            _git(self.root, "update-index", "--add", "--cacheinfo", f"160000,{revision},{path}")
        self._write(".agents/skills/demo/SKILL.md", _SKILL)
        before = _tree_bytes(self.base)

        rows = {item.locator.slug: item for item in self._scan().items}
        self.assertEqual(list(rows), ["absent", "embedded", "leaf", "nested", "submodule"])
        self.assertTrue(all(item.local_status == "invalid" and item.digest is None for item in rows.values()))
        self.assertIn("Nested checkout", rows["embedded"].reason or "")
        self.assertIn("submodule boundary", rows["leaf"].reason or "")
        codex = self._scan("skills", "codex")
        self.assertEqual(codex.items, ())
        self.assertIn("submodule boundary", codex.issues[0].reason)
        self.assertEqual(_tree_bytes(self.base), before)

    def test_bad_markdown_bad_paths_and_read_bounds_produce_specific_statuses(self) -> None:
        for name, contents in (
            ("unterminated", b"---\nname: demo\n"),
            ("encoding", b"\xff"),
            ("duplicate", b"---\nname: demo\nname: other\n---\nbody\n"),
            ("structure", b"---\n[]\n---\nbody\n"),
            ("alias", b"---\nname: &value demo\ndescription: *value\n---\nbody\n"),
        ):
            self._write(f".claude/skills/{name}/SKILL.md", contents)
        self._write(".claude/skills/missing/help.md", b"no manifest")
        self._write(".claude/skills/bad slug/SKILL.md", _SKILL)
        self._write(".claude/skills/bad-file/SKILL.md", _SKILL)
        self._write(".claude/skills/bad-file/question?.txt", b"invalid on other filesystems")
        self._write(".claude/skills/too-many/SKILL.md", _SKILL)
        self._write(".claude/skills/too-many/a", b"")
        self._write(".claude/skills/too-many/b", b"")
        self._write(".claude/skills/oversized/SKILL.md", b"a" * 300_000)
        self._write(".claude/agents/bad.md", b"Missing agent metadata.")
        self._write(".claude/commands/bad.md", b"---\ndescription: [\n---\nbody\n")
        self._write(".agents/skills/bad/SKILL.md", b"Missing Codex metadata.")
        with patch("harness_asset_manager.application.projects.discovery._MAX_PACKAGE_ENTRIES", 2):
            result = self._scan()

        for item in result.items:
            with self.subTest(slug=item.locator.slug):
                self.assertEqual(item.local_status, "invalid")
                self.assertIsNone(item.digest)
                self.assertTrue(item.reason)
        self.assertEqual(len(result.items), 9)
        self.assertEqual(result.issues[0].relative_path, ".claude/skills/bad slug")
        self.assertIn("byte limit", next(item.reason or "" for item in result.items if item.locator.slug == "oversized"))
        for family, harness in (("agents", "claude"), ("slash_commands", "claude"), ("skills", "codex")):
            self.assertEqual(self._scan(family, harness).items[0].local_status, "invalid")

    def test_case_and_unicode_name_ambiguity_is_deterministic(self) -> None:
        self._write(".claude/skills/demo/SKILL.md", _SKILL)
        self._write(".claude/skills/demo/Straße.txt", b"first")
        self._write(".claude/skills/demo/STRASSE.txt", b"second")
        self._write(".claude/skills/Straße/SKILL.md", _SKILL)
        self._write(".claude/skills/strasse/SKILL.md", _SKILL)
        paths = list((self.root / ".claude/skills").iterdir())
        if len(paths) != 3 or len(list((self.root / ".claude/skills/demo").iterdir())) != 3:
            self.skipTest("filesystem merges Unicode case aliases on creation")
        self._write(".claude/skills/ALIAS/SKILL.md", _SKILL)
        self.assertEqual(unicodedata.normalize("NFC", "Straße".casefold()), "strasse")

        result = self._scan()
        self.assertEqual(result, self._scan())
        self.assertEqual(
            [(item.locator.slug, item.local_status) for item in result.items],
            [("alias", "invalid"), ("demo", "invalid"), ("strasse", "collision")],
        )
        self.assertIn("ambiguous filenames", result.items[1].reason or "")
        self.assertEqual(result.items[2].relative_path, ".claude/skills/strasse")

    def test_git_inspection_ignores_fsmonitor_and_environment_overrides(self) -> None:
        self._write(".claude/skills/demo/SKILL.md", _SKILL)
        _git(self.root, "add", ".claude")
        sentinel = self.base / "unexpected-fsmonitor"
        monitor = self._write("monitor", f"#!/bin/sh\ntouch '{sentinel}'\n".encode(), root=self.base)
        monitor.chmod(0o755)
        _git(self.root, "config", "core.fsmonitor", str(monitor))
        before = _tree_bytes(self.base)

        with patch.dict(os.environ, {"GIT_DIR": str(self.base / "unrelated"), "GIT_INDEX_FILE": "/unused"}):
            self.assertEqual(self._scan().items[0].local_status, "unmanaged")
        self.assertFalse(sentinel.exists())
        self.assertEqual(_tree_bytes(self.base), before)

    def test_git_index_bound_fails_closed_instead_of_discovering_partial_results(self) -> None:
        self._write(".claude/skills/demo/SKILL.md", _SKILL)
        _git(self.root, "add", ".claude")
        before = _tree_bytes(self.base)

        with (
            patch("harness_asset_manager.application.projects.discovery._MAX_INDEX_OUTPUT", 1),
            self.assertRaises(MutationError) as blocked,
        ):
            self._scan()
        self.assertEqual(blocked.exception.status, 422)
        self.assertIn("Git index", str(blocked.exception))
        self.assertEqual(_tree_bytes(self.base), before)

    def test_replacing_a_target_directory_mid_read_reports_conflict(self) -> None:
        path = self._write(".claude/skills/demo/SKILL.md", _SKILL)
        target = path.parent.parent

        def remove_target(*args, **kwargs):
            read = probe_file(*args, **kwargs)
            target.rename(target.with_name("detached"))
            return read

        with (
            patch("harness_asset_manager.application.projects.discovery.probe_file", side_effect=remove_target),
            self.assertRaises(MutationError) as changed,
        ):
            self._scan()
        self.assertEqual(changed.exception.status, 409)
        self.assertEqual((target.with_name("detached") / "demo" / "SKILL.md").read_bytes(), _SKILL)

    def test_unsupported_disabled_and_invalid_locator_inputs_fail_closed(self) -> None:
        for harness, family in (("codex", "agents"), ("claude", "configs")):
            with self.assertRaises(MutationError) as unsupported:
                self._scan(family, harness)
            self.assertEqual(unsupported.exception.status, 422)
        with self.assertRaises(MutationError) as invalid:
            self.discovery.scan(self.project.id, "claude", "skills", sources={"../escape": SourceObservation()})
        self.assertEqual(invalid.exception.status, 422)

        self.registry.update(self.project.id, None, ("codex",))
        with self.assertRaises(MutationError) as disabled:
            self._scan()
        self.assertEqual(disabled.exception.status, 422)
        with self.assertRaises(MutationError) as unknown:
            self.discovery.scan(uuid4(), "codex", "skills")
        self.assertEqual(unknown.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
