from __future__ import annotations

import json
import unittest
from pathlib import PurePosixPath
from uuid import UUID

from harness_asset_manager.application.projects.contracts import (
    SINGLE_FILE_NAME,
    RevisionFile,
)
from harness_asset_manager.application.projects.lockfile import (
    LOCKFILE_NAME,
    InstallPin,
    LockfileError,
    decode_lockfile,
    encode_lockfile,
    project_asset_path,
)
from harness_asset_manager.application.projects.revisions import snapshot_digest

_SOURCE_ID = UUID("12345678-1234-4aaa-aaaa-123456789abc")
_SOURCE = (RevisionFile(SINGLE_FILE_NAME, b"source\r\n", False),)
_RENDERED = (RevisionFile(SINGLE_FILE_NAME, b"source\n", False),)
_REVISION = snapshot_digest(_SOURCE)
_INSTALLED = snapshot_digest(_RENDERED)


class ProjectLockfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pin = InstallPin("claude", "agents", "demo", _SOURCE_ID, _REVISION, _INSTALLED)

    def test_v1_bytes_are_deterministic_and_portable(self) -> None:
        earlier = InstallPin("claude", "agents", "alpha", _SOURCE_ID, _REVISION, _INSTALLED)
        command = InstallPin("claude", "slash_commands", "alpha", _SOURCE_ID, _REVISION, _INSTALLED)
        other = InstallPin("codex", "skills", "alpha", _SOURCE_ID, _REVISION, _REVISION)
        expected = (earlier, self.pin, command, other)
        data = encode_lockfile(reversed(expected))
        self.assertEqual(data, encode_lockfile(expected))
        self.assertEqual(data, encode_lockfile(decode_lockfile(data)))
        self.assertEqual(decode_lockfile(data), expected)
        document = json.loads(data)
        self.assertEqual(set(document), {"schemaVersion", "installs"})
        self.assertEqual(document["schemaVersion"], 1)
        self.assertEqual(document["installs"][1], {
            "harness": "claude",
            "family": "agents",
            "slug": "demo",
            "sourceId": str(_SOURCE_ID),
            "revision": _REVISION,
            "installedDigest": _INSTALLED,
        })
        self.assertNotIn(b"/", data)
        self.assertTrue(data.endswith(b"\n"))
        self.assertEqual(LOCKFILE_NAME, ".harnessam.lock.json")
        self.assertEqual(self.pin.relative_path, PurePosixPath(".claude/agents/demo.md"))
        self.assertEqual(command.relative_path, PurePosixPath(".claude/commands/alpha.md"))
        self.assertEqual(other.relative_path, PurePosixPath(".agents/skills/alpha"))
        self.assertEqual(project_asset_path("claude", "skills", "alpha"), PurePosixPath(".claude/skills/alpha"))

    def test_fresh_clone_can_verify_installed_bytes_without_a_local_origin(self) -> None:
        pin, = decode_lockfile(encode_lockfile([self.pin]))
        self.assertNotEqual(pin.revision, pin.installed_digest)
        self.assertTrue(pin.matches_installed(_RENDERED))
        self.assertFalse(pin.matches_installed(_SOURCE))
        self.assertFalse(pin.matches_installed([RevisionFile(SINGLE_FILE_NAME, _RENDERED[0].content, True)]))

    def test_decoder_accepts_unordered_valid_pins_and_empty_lockfile(self) -> None:
        other = InstallPin("codex", "skills", "other", _SOURCE_ID, _REVISION, _REVISION)
        raw = json.loads(encode_lockfile([self.pin, other]))
        raw["installs"].reverse()
        self.assertEqual(decode_lockfile(json.dumps(raw).encode()), (self.pin, other))
        self.assertEqual(decode_lockfile(encode_lockfile([])), ())

    def test_rejects_future_or_non_integer_version_and_malformed_documents(self) -> None:
        for version in (0, 2, -1, "1", True, 1.0, None):
            with self.subTest(version=version), self.assertRaisesRegex(LockfileError, "schema version"):
                decode_lockfile(json.dumps({"schemaVersion": version, "installs": []}).encode())
        for data in (b"{}", b"[]", b"\xff", b'{"schemaVersion":1,"installs":{}}', b'{"schemaVersion":1,"installs":[]'):
            with self.subTest(data=data), self.assertRaises(LockfileError):
                decode_lockfile(data)

    def test_rejects_duplicate_json_keys_and_install_targets(self) -> None:
        data = encode_lockfile([self.pin])
        for duplicate in (
            data.replace(b'"schemaVersion": 1', b'"schemaVersion": 1, "schemaVersion": 1'),
            data.replace(b'"slug": "demo"', b'"slug": "other", "slug": "demo"'),
        ):
            with self.subTest(data=duplicate), self.assertRaisesRegex(LockfileError, "Duplicate lockfile JSON key"):
                decode_lockfile(duplicate)
        another = InstallPin("claude", "agents", "demo", _SOURCE_ID, _INSTALLED, _INSTALLED)
        actual = json.loads(data)
        actual["installs"].extend(json.loads(encode_lockfile([another]))["installs"])
        with self.assertRaisesRegex(LockfileError, "Duplicate lockfile asset target"):
            decode_lockfile(json.dumps(actual).encode())
        with self.assertRaisesRegex(LockfileError, "Duplicate lockfile asset target"):
            encode_lockfile([self.pin, another])

    def test_rejects_unsupported_targets_and_nonportable_fields(self) -> None:
        entry = json.loads(encode_lockfile([self.pin]))["installs"][0]
        for changes in (
            {"harness": "cursor"}, {"harness": "codex"}, {"family": "configs"},
            {"slug": "../file"}, {"slug": "demo\n"}, {"slug": "Demo"}, {"slug": "a" * 129},
            {"slug": "work/cmd"}, {"sourceId": "https://example.com/source"},
            {"sourceId": "urn:uuid:" + str(_SOURCE_ID)}, {"revision": _REVISION.upper()}, {"installedDigest": None},
            {"absolutePath": "/Users/local/checkouts"}, {"projectId": str(_SOURCE_ID)},
        ):
            raw = {"schemaVersion": 1, "installs": [entry | changes]}
            with self.subTest(changes=changes), self.assertRaises(LockfileError):
                decode_lockfile(json.dumps(raw).encode())
        with self.assertRaises(LockfileError):
            InstallPin("codex", "agents", "demo", _SOURCE_ID, _REVISION, _INSTALLED)
        with self.assertRaises(LockfileError):
            encode_lockfile(decode_lockfile(b'{"schemaVersion":1,"installs":[],"url":"https://example.com"}'))
