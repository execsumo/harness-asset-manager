from __future__ import annotations

import shutil
import threading
import unittest
from pathlib import Path

from harness_asset_manager.application.skills.inventory import SkillInventory
from harness_asset_manager.application.skills.manifest import SkillStoreEntry
from harness_asset_manager.application.skills.package import fingerprint_package
from harness_asset_manager.errors import MutationError
from tests.support.app_harness import AppTestHarness
from tests.support.fake_home import (
    seed_alias_bound_fixture,
    seed_discovery_bound_fixture,
    seed_shared_only_fixture,
    seed_skill_package,
    seed_store_manifest,
)


def seed_local_changes_fixture(spec):
    package_root = seed_skill_package(
        spec.skills_store_root,
        "audit-skill",
        "Audit Skill",
        body="customized version",
        source_kind="github",
        source_locator="github:mode-io/audit-skill",
    )
    revision, _ = fingerprint_package(package_root)
    seed_store_manifest(
        spec,
        [
            SkillStoreEntry(
                package_dir="audit-skill",
                declared_name="Audit Skill",
                source_kind="github",
                source_locator="github:mode-io/audit-skill",
                revision=f"{revision}-recorded",
            )
        ],
    )


def seed_origin_shared_fixture(spec):
    package_root = seed_skill_package(
        spec.skills_store_root,
        "policy-kit",
        "Policy Kit",
        body="Opencode originated policy.",
    )
    revision, _ = fingerprint_package(package_root)
    seed_store_manifest(
        spec,
        [
            SkillStoreEntry(
                package_dir="policy-kit",
                declared_name="Policy Kit",
                source_kind="centralized",
                source_locator="centralized:Policy Kit",
                revision=revision,
                origin_harness="opencode",
            )
        ],
    )


def seed_delete_fixture(spec):
    seed_shared_only_fixture(spec)
    target = spec.skills_store_root / "shared-audit"
    for path in (
        spec.codex_root / "shared-audit",
        spec.claude_root / "shared-audit",
        spec.opencode_root / "shared-audit",
    ):
        path.symlink_to(target)


def seed_delete_preflight_failure_fixture(spec):
    seed_shared_only_fixture(spec)
    target = spec.skills_store_root / "shared-audit"
    (spec.codex_root / "shared-audit").symlink_to(target)
    seed_skill_package(spec.claude_root, "shared-audit", "Shared Audit", body="local conflict")


def seed_unmanage_fixture(spec):
    seed_shared_only_fixture(spec)
    target = spec.skills_store_root / "shared-audit"
    for path in (
        spec.codex_root / "shared-audit",
        spec.claude_root / "shared-audit",
    ):
        path.symlink_to(target)


def seed_cursor_owned_skill_fixture(spec):
    seed_skill_package(spec.cursor_owned_root, "cursor-built", "Cursor Built")


def seed_auto_adopt_skill_fixture(spec):
    seed_skill_package(spec.claude_root, "auto-local", "Auto Local", body="from harness")


def seed_existing_hermes_managed_package_fixture(spec):
    package_root = seed_skill_package(
        spec.skills_store_root,
        "defuddle",
        "defuddle",
        body="Existing package from a remote Hermes origin.",
    )
    seed_skill_package(
        spec.codex_root,
        "defuddle",
        "defuddle",
        body="Existing package from a remote Hermes origin.",
    )
    revision, _ = fingerprint_package(package_root)
    seed_store_manifest(
        spec,
        [
            SkillStoreEntry(
                package_dir="defuddle",
                declared_name="defuddle",
                source_kind="centralized",
                source_locator="centralized:defuddle",
                revision=revision,
                origin_harness="hermes",
            )
        ],
    )


def seed_hermes_category_duplicate_fixture(spec):
    managed_copy = seed_skill_package(
        spec.skills_store_root,
        "xurl",
        "xurl",
        body="The managed copy was adopted before the Hermes source changed.",
    )
    seed_skill_package(
        spec.hermes_skills_root / "social-media",
        "xurl",
        "xurl",
        body="The current Hermes source copy has newer guidance.",
    )
    revision, _ = fingerprint_package(managed_copy)
    seed_store_manifest(
        spec,
        [
            SkillStoreEntry(
                package_dir="xurl",
                declared_name="xurl",
                source_kind="centralized",
                source_locator="centralized:xurl",
                revision=revision,
                origin_harness="hermes",
            )
        ],
    )


def seed_hermes_bundled_exclusion_fixture(spec):
    bundled = seed_skill_package(
        spec.hermes_skills_root / "builtin",
        "bundled-core",
        "Bundled Core",
    )
    seed_skill_package(
        spec.hermes_skills_root / "local",
        "user-helper",
        "User Helper",
    )
    (spec.hermes_skills_root / ".bundled_manifest").write_text(
        "Bundled Core:0123456789abcdef\n",
        encoding="utf-8",
    )
    managed_copy = seed_skill_package(
        spec.skills_store_root,
        "bundled-core",
        "Bundled Core",
    )
    revision, _ = fingerprint_package(managed_copy)
    seed_store_manifest(
        spec,
        [
            SkillStoreEntry(
                package_dir="bundled-core",
                declared_name="Bundled Core",
                source_kind="centralized",
                source_locator="centralized:Bundled Core",
                revision=revision,
                origin_harness="hermes",
            )
        ],
    )
    return bundled


def seed_hermes_external_hub_fixture(spec):
    seed_skill_package(
        spec.hermes_skills_root / "community",
        "external-helper",
        "External Helper",
    )
    hub_lock = spec.hermes_skills_root / ".hub" / "lock.json"
    hub_lock.parent.mkdir(parents=True, exist_ok=True)
    hub_lock.write_text(
        """{
  "version": 1,
  "installed": {
    "external-helper": {
      "source": "github",
      "identifier": "github/example/external-helper",
      "trust_level": "community",
      "install_path": "community/external-helper"
    }
  }
}
""",
        encoding="utf-8",
    )


class SkillsMutationTests(unittest.TestCase):

    def test_existing_hermes_origin_package_is_managed_not_adoptable(self) -> None:
        with AppTestHarness(
            fixture_factory=seed_existing_hermes_managed_package_fixture,
            omit_clis=("hermes",),
        ) as harness:
            skills = harness.get_json("/api/skills")
            defuddle = next(row for row in skills["rows"] if row["name"] == "defuddle")

            self.assertEqual(defuddle["displayStatus"], "Managed")
            self.assertEqual(
                defuddle["actions"],
                {"canManage": False, "canStopManaging": True, "canDelete": True},
            )

    def test_hermes_category_source_matches_existing_managed_skill(self) -> None:
        with AppTestHarness(fixture_factory=seed_hermes_category_duplicate_fixture) as harness:
            skills = harness.get_json("/api/skills")
            xurl_rows = [row for row in skills["rows"] if row["name"] == "xurl"]

            self.assertEqual(len(xurl_rows), 1)
            self.assertEqual(xurl_rows[0]["displayStatus"], "Managed")
            self.assertEqual(
                xurl_rows[0]["actions"],
                {"canManage": False, "canStopManaging": True, "canDelete": True},
            )

    def test_auto_adopt_enabled_skill_moves_local_folder_into_store(self) -> None:
        with AppTestHarness(fixture_factory=seed_auto_adopt_skill_fixture) as harness:
            harness.put_json("/api/settings/auto-adopt/skills", {"enabled": True})

            skills = harness.get_json("/api/skills")
            adopted = next(row for row in skills["rows"] if row["name"] == "Auto Local")

            self.assertEqual(adopted["displayStatus"], "Managed")
            self.assertTrue((harness.spec.claude_root / "auto-local").is_symlink())
            self.assertTrue((harness.spec.skills_store_root / "auto-local").is_dir())


    def test_hermes_external_hub_skill_can_be_managed_and_enabled_everywhere(self) -> None:
        with AppTestHarness(fixture_factory=seed_hermes_external_hub_fixture) as harness:
            skills = harness.get_json("/api/skills")
            external = next(row for row in skills["rows"] if row["name"] == "External Helper")

            harness.post_json(f"/api/skills/{external['skillRef']}/manage")
            manifest = harness.container.skills_read_models.store.scan()
            managed = next(item for item in manifest.packages if item.package.declared_name == "External Helper")

            self.assertEqual(managed.origin_harness, "hermes")
            self.assertEqual(managed.package.source.kind, "github")
            self.assertEqual(managed.package.source.locator, "github/example/external-helper")

            refreshed = harness.get_json("/api/skills")
            external = next(row for row in refreshed["rows"] if row["name"] == "External Helper")
            result = harness.post_json(
                f"/api/skills/{external['skillRef']}/enable",
                {"harness": "codex"},
            )

            self.assertTrue(result["ok"])
            self.assertTrue((harness.spec.codex_root / "external-helper").is_symlink())

    def test_hermes_bundled_skills_stay_hidden_but_local_skills_are_adoptable(self) -> None:
        with AppTestHarness(fixture_factory=seed_hermes_bundled_exclusion_fixture) as harness:
            skills = harness.get_json("/api/skills")

            self.assertNotIn("Bundled Core", [row["name"] for row in skills["rows"]])
            self.assertIn("User Helper", [row["name"] for row in skills["rows"]])

            result = harness.post_json("/api/skills/manage-all")
            refreshed = harness.get_json("/api/skills")

            self.assertTrue(result["ok"])
            self.assertNotIn("Bundled Core", [row["name"] for row in refreshed["rows"]])
            self.assertIn("User Helper", [row["name"] for row in refreshed["rows"]])
            bundled_dir = harness.spec.hermes_skills_root / "builtin" / "bundled-core"
            self.assertTrue((bundled_dir / "SKILL.md").is_file())
            self.assertFalse(bundled_dir.is_symlink())

    def test_origin_metadata_exposes_every_harness_cell(self) -> None:
        with AppTestHarness(fixture_factory=seed_origin_shared_fixture) as harness:
            skills = harness.get_json("/api/skills")
            policy = next(row for row in skills["rows"] if row["name"] == "Policy Kit")
            detail = harness.get_json(f"/api/skills/{policy['skillRef']}")

            self.assertEqual(len(policy["cells"]), len(skills["harnessColumns"]))
            self.assertEqual(len(detail["harnessCells"]), len(skills["harnessColumns"]))
            self.assertIn("codex", [cell["harness"] for cell in policy["cells"]])
            self.assertEqual(len(skills["harnessColumns"]), 6)

    def test_enable_allows_harnesses_other_than_origin(self) -> None:
        with AppTestHarness(fixture_factory=seed_origin_shared_fixture) as harness:
            skills = harness.get_json("/api/skills")
            policy = next(row for row in skills["rows"] if row["name"] == "Policy Kit")

            result = harness.post_json(
                f"/api/skills/{policy['skillRef']}/enable",
                {"harness": "codex"},
            )

            self.assertTrue(result["ok"])
            self.assertTrue((harness.spec.codex_root / "policy-kit").is_symlink())

    def test_set_harnesses_targets_all_enabled_installed_harnesses(self) -> None:
        with AppTestHarness(fixture_factory=seed_origin_shared_fixture) as harness:
            skills = harness.get_json("/api/skills")
            policy = next(row for row in skills["rows"] if row["name"] == "Policy Kit")

            result = harness.post_json(
                f"/api/skills/{policy['skillRef']}/set-harnesses",
                {"target": "enabled"},
            )

            self.assertTrue(result["ok"])
            self.assertEqual(
                set(result["succeeded"]),
                {"codex", "claude", "cursor", "opencode", "hermes", "agy"},
            )
            self.assertTrue((harness.spec.codex_root / "policy-kit").is_symlink())
            self.assertTrue((harness.spec.claude_root / "policy-kit").is_symlink())
            self.assertTrue((harness.spec.cursor_root / "policy-kit").is_symlink())
            self.assertTrue((harness.spec.opencode_root / "policy-kit").is_symlink())
            self.assertTrue((harness.spec.hermes_skills_root / "harnessam" / "policy-kit").is_symlink())
            self.assertTrue((harness.spec.agy_root / "policy-kit").is_symlink())

    def test_manage_records_origin_only(self) -> None:
        with AppTestHarness(mixed=True) as harness:
            skills = harness.get_json("/api/skills")
            trace_lens = next(row for row in skills["rows"] if row["name"] == "Trace Lens")

            harness.post_json(f"/api/skills/{trace_lens['skillRef']}/manage")
            manifest = harness.container.skills_read_models.store.scan()
            managed = next(item for item in manifest.packages if item.package.declared_name == "Trace Lens")

            self.assertEqual(managed.origin_harness, "claude")

    def test_enable_managed_skill_creates_symlink(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")

            result = harness.post_json(f"/api/skills/{shared_entry['skillRef']}/enable", {"harness": "codex"})

            self.assertTrue(result["ok"])
            self.assertTrue((harness.spec.codex_root / "shared-audit").is_symlink())

    def test_disable_managed_skill_removes_symlink(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")
            harness.post_json(f"/api/skills/{shared_entry['skillRef']}/enable", {"harness": "codex"})

            result = harness.post_json(f"/api/skills/{shared_entry['skillRef']}/disable", {"harness": "codex"})

            self.assertTrue(result["ok"])
            self.assertFalse((harness.spec.codex_root / "shared-audit").exists())

    def test_per_harness_toggle_removes_discovery_root_binding(self) -> None:
        with AppTestHarness(fixture_factory=seed_discovery_bound_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")
            discovery_link = harness.spec.home / ".gemini" / "skills" / "shared-audit"

            disabled = harness.post_json(
                f"/api/skills/{shared_entry['skillRef']}/disable",
                {"harness": "agy"},
            )

            self.assertTrue(disabled["ok"])
            self.assertFalse(discovery_link.exists())

            enabled = harness.post_json(
                f"/api/skills/{shared_entry['skillRef']}/enable",
                {"harness": "agy"},
            )
            self.assertTrue(enabled["ok"])
            self.assertTrue((harness.spec.agy_root / "shared-audit").is_symlink())

            disabled_again = harness.post_json(
                f"/api/skills/{shared_entry['skillRef']}/disable",
                {"harness": "agy"},
            )
            self.assertTrue(disabled_again["ok"])
            self.assertFalse((harness.spec.agy_root / "shared-audit").exists())

    def test_rows_report_the_package_folder_slug_separately_from_the_display_name(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            rows = harness.get_json("/api/skills")["rows"]
            shared_entry = next(row for row in rows if row["name"] == "Shared Audit")
            self.assertEqual(shared_entry["slug"], "shared-audit")
            self.assertTrue(all(row["slug"] for row in rows))

    def test_toggle_handles_binding_name_different_from_package_dir(self) -> None:
        with AppTestHarness(fixture_factory=seed_alias_bound_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")
            alias = harness.spec.agy_root / "agtx-shared-audit"

            disabled = harness.post_json(
                f"/api/skills/{shared_entry['skillRef']}/disable",
                {"harness": "agy"},
            )

            self.assertTrue(disabled["ok"])
            self.assertFalse(alias.exists())

    def test_create_skill_writes_a_conformant_package_and_binds_chosen_harnesses(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            result = harness.post_json(
                "/api/skills",
                {
                    "name": "Release Notes Writer",
                    "description": "Draft release notes from a changelog.",
                    "body": "# Release Notes Writer\n\nSummarise each merged PR.",
                    "metadata": [{"key": "license", "value": "MIT"}],
                    "harnesses": ["claude"],
                },
            )

            self.assertTrue(result["ok"])
            self.assertEqual(result["skillRef"], "shared:release-notes-writer")
            self.assertEqual(result["name"], "release-notes-writer")
            self.assertEqual(result["boundHarnesses"], ["claude"])
            self.assertEqual(result["harnessFailures"], [])

            document = (
                harness.spec.skills_store_root / "release-notes-writer" / "SKILL.md"
            ).read_text(encoding="utf-8")
            self.assertIn("name: release-notes-writer", document)
            self.assertIn("description: Draft release notes from a changelog.", document)
            self.assertIn("license: MIT", document)
            self.assertIn("Summarise each merged PR.", document)
            self.assertTrue((harness.spec.claude_root / "release-notes-writer").is_symlink())

            rows = harness.get_json("/api/skills")["rows"]
            created = next(row for row in rows if row["skillRef"] == "shared:release-notes-writer")
            self.assertEqual(created["displayStatus"], "Managed")
            # The package directory and `name` are written from the same slug, so a
            # skill authored here opens with nothing for the standards check to say.
            self.assertEqual(created["conformance"], [])

    def test_create_skill_without_harnesses_lands_in_the_store_unbound(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            result = harness.post_json(
                "/api/skills",
                {"name": "quiet-skill", "description": "Bound to nothing yet."},
            )

            self.assertTrue(result["ok"])
            self.assertEqual(result["boundHarnesses"], [])
            self.assertTrue((harness.spec.skills_store_root / "quiet-skill" / "SKILL.md").is_file())
            self.assertFalse((harness.spec.claude_root / "quiet-skill").exists())

    def test_create_skill_reports_an_unbindable_harness_without_losing_the_package(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            result = harness.post_json(
                "/api/skills",
                {
                    "name": "partial-skill",
                    "description": "One good target, one bad one.",
                    "harnesses": ["claude", "not-a-harness"],
                },
            )

            self.assertFalse(result["ok"])
            self.assertEqual(result["boundHarnesses"], ["claude"])
            self.assertEqual([f["harness"] for f in result["harnessFailures"]], ["not-a-harness"])
            self.assertTrue((harness.spec.skills_store_root / "partial-skill" / "SKILL.md").is_file())
            self.assertTrue((harness.spec.claude_root / "partial-skill").is_symlink())

    def test_create_skill_rejects_a_duplicate_package_directory(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            harness.post_json(
                "/api/skills",
                {"name": "audit-helper", "description": "The first one."},
            )

            harness.post_json(
                "/api/skills",
                {"name": "Audit Helper", "description": "Slugs to the same directory."},
                expected_status=409,
            )

    def test_create_skill_rejects_an_unusable_name_or_a_missing_description(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            harness.post_json(
                "/api/skills",
                {"name": "---", "description": "Nothing survives the slug."},
                expected_status=400,
            )
            harness.post_json(
                "/api/skills",
                {"name": "no-description", "description": "   "},
                expected_status=400,
            )

    def test_create_skill_ignores_metadata_that_would_duplicate_a_known_key(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            harness.post_json(
                "/api/skills",
                {
                    "name": "single-name",
                    "description": "The real description.",
                    "metadata": [
                        {"key": "name", "value": "impostor"},
                        {"key": "description", "value": "impostor"},
                        {"key": "", "value": "dropped"},
                    ],
                },
            )

            document = (
                harness.spec.skills_store_root / "single-name" / "SKILL.md"
            ).read_text(encoding="utf-8")
            self.assertEqual(document.count("name:"), 1)
            self.assertEqual(document.count("description:"), 1)
            self.assertIn("The real description.", document)
            self.assertNotIn("impostor", document)

    def test_set_skill_harnesses_enables_every_live_harness(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")

            result = harness.post_json(
                f"/api/skills/{shared_entry['skillRef']}/set-harnesses",
                {"target": "enabled"},
            )

            self.assertTrue(result["ok"])
            self.assertEqual(result["failed"], [])
            self.assertGreater(len(result["succeeded"]), 0)
            # Every reported harness flip ran through the sequential server-side
            # fanout, so each one must now be symlinked without the old parallel race.
            for harness_name in result["succeeded"]:
                link_root = getattr(harness.spec, f"{harness_name}_root", None)
                if link_root is None:
                    continue
                self.assertTrue((link_root / "shared-audit").is_symlink(), harness_name)

    def test_set_skill_harnesses_disables_every_live_harness(self) -> None:
        with AppTestHarness(fixture_factory=seed_delete_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")

            result = harness.post_json(
                f"/api/skills/{shared_entry['skillRef']}/set-harnesses",
                {"target": "disabled"},
            )

            self.assertTrue(result["ok"])
            self.assertEqual(result["failed"], [])
            self.assertGreater(len(result["succeeded"]), 0)
            self.assertFalse((harness.spec.codex_root / "shared-audit").exists())
            self.assertFalse((harness.spec.claude_root / "shared-audit").exists())
            self.assertFalse((harness.spec.opencode_root / "shared-audit").exists())

    def test_set_skill_harnesses_is_noop_when_already_at_target(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")

            # Fresh shared-only fixture has zero symlinks, so target=disabled is a no-op.
            result = harness.post_json(
                f"/api/skills/{shared_entry['skillRef']}/set-harnesses",
                {"target": "disabled"},
            )

            self.assertTrue(result["ok"])
            self.assertEqual(result["succeeded"], [])
            self.assertEqual(result["failed"], [])

    def test_set_skill_harnesses_rejects_invalid_target(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")

            harness.post_json(
                f"/api/skills/{shared_entry['skillRef']}/set-harnesses",
                {"target": "sideways"},
                expected_status=422,
            )

    def test_set_skill_harnesses_only_targets_available_harnesses(self) -> None:
        """Bulk set-all must not write symlinks into folders no runtime reads.

        With only codex + claude CLIs available on PATH, enabling-all should
        produce symlinks in those two managed roots plus any valid app-probed
        harnesses, regardless of how many harnesses are supported in the catalog.
        """
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            # Simulate missing non-core CLIs by removing their stubs from the
            # fake PATH. Cursor may still be available through its app probe.
            for cli in ("cursor-agent", "opencode", "hermes", "agy"):
                stub = harness.spec.bin_dir / cli
                if stub.exists():
                    stub.unlink()
            harness.container.skills_read_models.invalidate()

            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")

            # Uninstalled harnesses are excluded from columns entirely.
            installed_by_harness = {col["harness"]: col["installed"] for col in skills["harnessColumns"]}
            self.assertTrue(installed_by_harness["codex"])
            self.assertTrue(installed_by_harness["claude"])
            self.assertNotIn("opencode", installed_by_harness)
            self.assertNotIn("hermes", installed_by_harness)
            self.assertNotIn("agy", installed_by_harness)

            result = harness.post_json(
                f"/api/skills/{shared_entry['skillRef']}/set-harnesses",
                {"target": "enabled"},
            )

            self.assertTrue(result["ok"])
            self.assertEqual(result["failed"], [])
            # Only installed or otherwise interactable harnesses should flip.
            expected = {"codex", "claude"}
            if installed_by_harness.get("cursor"):
                expected.add("cursor")
            self.assertEqual(set(result["succeeded"]), expected)
            self.assertTrue((harness.spec.codex_root / "shared-audit").is_symlink())
            self.assertTrue((harness.spec.claude_root / "shared-audit").is_symlink())
            if installed_by_harness.get("cursor"):
                self.assertTrue((harness.spec.cursor_root / "shared-audit").is_symlink())
            else:
                self.assertFalse((harness.spec.cursor_root / "shared-audit").exists())
            self.assertFalse((harness.spec.agy_root / "shared-audit").exists())
            # Unavailable harness folders remain untouched.
            self.assertFalse((harness.spec.opencode_root / "shared-audit").exists())
            self.assertFalse((harness.spec.hermes_skills_root / "harnessam" / "shared-audit").exists())

    def test_manage_skill_replaces_found_local_copy_with_managed_links(self) -> None:
        with AppTestHarness(mixed=True) as harness:
            skills = harness.get_json("/api/skills")
            trace_lens = next(row for row in skills["rows"] if row["name"] == "Trace Lens")

            result = harness.post_json(f"/api/skills/{trace_lens['skillRef']}/manage")
            refreshed = harness.get_json("/api/skills")

            self.assertTrue(result["ok"])
            managed_trace = next(row for row in refreshed["rows"] if row["name"] == "Trace Lens")
            self.assertEqual(managed_trace["displayStatus"], "Managed")
            self.assertTrue((harness.spec.codex_root / "trace-lens-copy").is_symlink())
            self.assertTrue((harness.spec.claude_root / "trace-lens-copy").is_symlink())
            self.assertTrue((harness.spec.opencode_root / "trace-lens-copy").is_symlink())
            self.assertTrue((harness.spec.codex_legacy_root / "trace-lens").is_dir())
            self.assertFalse((harness.spec.codex_legacy_root / "trace-lens").is_symlink())

    def test_manage_all_skills_centralizes_all_found_local_rows(self) -> None:
        with AppTestHarness(mixed=True) as harness:
            result = harness.post_json("/api/skills/manage-all")
            refreshed = harness.get_json("/api/skills")

            self.assertTrue(result["ok"])
            self.assertGreater(result["managedCount"], 0)
            self.assertEqual(result["failures"], [])
            self.assertEqual(refreshed["summary"]["unmanaged"], 0)

    def test_manage_all_ignores_cursor_owned_skills_cursor_directory(self) -> None:
        with AppTestHarness(fixture_factory=seed_cursor_owned_skill_fixture) as harness:
            skills = harness.get_json("/api/skills")

            self.assertNotIn("Cursor Built", [row["name"] for row in skills["rows"]])

            result = harness.post_json("/api/skills/manage-all")

            self.assertTrue(result["ok"])
            self.assertEqual(result["managedCount"], 0)
            self.assertEqual(result["failures"], [])
            self.assertTrue((harness.spec.cursor_owned_root / "cursor-built" / "SKILL.md").is_file())
            self.assertFalse((harness.spec.cursor_owned_root / "cursor-built").is_symlink())
            self.assertFalse((harness.spec.cursor_root / "cursor-built").exists())

    def test_manage_rejects_missing_harness_install_before_creating_bindings(self) -> None:
        with AppTestHarness(mixed=True) as harness:
            skills = harness.get_json("/api/skills")
            trace_lens = next(row for row in skills["rows"] if row["name"] == "Trace Lens")
            entry = harness.container.skills_queries.require_entry(trace_lens["skillRef"])
            (harness.spec.bin_dir / "codex").unlink()
            harness.container.skills_read_models.invalidate()

            with self.assertRaises(MutationError) as ctx:
                harness.container.skills_mutations.manage_entry(entry)

            self.assertIn("Codex is not installed or not available on PATH", str(ctx.exception))
            self.assertFalse((harness.spec.codex_root / "trace-lens-copy").exists())
            self.assertFalse((harness.spec.claude_root / "trace-lens-copy").is_symlink())
            self.assertFalse((harness.spec.opencode_root / "trace-lens-copy").exists())

    def test_manage_unknown_skill_returns_404(self) -> None:
        with AppTestHarness() as harness:
            result = harness.post_json("/api/skills/missing-ref/manage", expected_status=404)
            self.assertEqual(result["code"], "skill_not_found")
            self.assertIn("unknown skill ref", result["error"])

    def test_update_refuses_locally_modified_managed_skill(self) -> None:
        with AppTestHarness(fixture_factory=seed_local_changes_fixture) as harness:
            skills = harness.get_json("/api/skills")
            audit = next(row for row in skills["rows"] if row["name"] == "Audit Skill")
            detail = harness.get_json(f"/api/skills/{audit['skillRef']}")
            source_status = harness.get_json(f"/api/skills/{audit['skillRef']}/source-status")
            result = harness.post_json(f"/api/skills/{audit['skillRef']}/update", expected_status=400)

            self.assertEqual(detail["displayStatus"], "Managed")
            self.assertEqual(detail["attentionMessage"], "Local changes detected. Source updates are disabled.")
            self.assertEqual(source_status["updateStatus"], "local_changes_detected")
            self.assertEqual(result["error"], "Local changes detected. Source updates are disabled.")

    def test_unmanage_restores_real_local_copies_for_currently_enabled_harnesses(self) -> None:
        with AppTestHarness(fixture_factory=seed_unmanage_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")

            result = harness.post_json(f"/api/skills/{shared_entry['skillRef']}/unmanage")

            self.assertTrue(result["ok"])
            self.assertFalse((harness.spec.skills_store_root / "shared-audit").exists())
            self.assertTrue((harness.spec.codex_root / "shared-audit").is_dir())
            self.assertFalse((harness.spec.codex_root / "shared-audit").is_symlink())
            self.assertTrue((harness.spec.claude_root / "shared-audit").is_dir())
            self.assertFalse((harness.spec.claude_root / "shared-audit").is_symlink())
            self.assertFalse((harness.spec.cursor_root / "shared-audit").exists())

            refreshed = harness.get_json("/api/skills")
            restored = [row for row in refreshed["rows"] if row["name"] == "Shared Audit"]
            self.assertEqual(len(restored), 1)
            self.assertEqual(restored[0]["displayStatus"], "Unmanaged")

    def test_unmanage_rejects_skills_with_no_enabled_harnesses(self) -> None:
        with AppTestHarness(fixture_factory=seed_shared_only_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")

            result = harness.post_json(f"/api/skills/{shared_entry['skillRef']}/unmanage", expected_status=400)

            self.assertIn("turn on at least one harness", result["error"])
            self.assertTrue((harness.spec.skills_store_root / "shared-audit").is_dir())

    def test_unmanage_refuses_to_touch_disabled_harness_bindings(self) -> None:
        with AppTestHarness(fixture_factory=seed_unmanage_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")
            harness.put_json("/api/settings/harnesses/codex/support", {"enabled": False})

            result = harness.post_json(f"/api/skills/{shared_entry['skillRef']}/unmanage", expected_status=409)

            self.assertIn("disabled harnesses still have bindings", result["error"])
            self.assertTrue((harness.spec.codex_root / "shared-audit").is_symlink())
            self.assertTrue((harness.spec.skills_store_root / "shared-audit").is_dir())

    def test_unmanage_rejects_unmanaged_skills(self) -> None:
        with AppTestHarness(mixed=True) as harness:
            skills = harness.get_json("/api/skills")
            unmanaged = next(row for row in skills["rows"] if row["name"] == "Trace Lens")

            unmanaged_result = harness.post_json(f"/api/skills/{unmanaged['skillRef']}/unmanage", expected_status=400)

            self.assertIn("only managed shared-store skills can be moved back to unmanaged", unmanaged_result["error"])

    def test_delete_managed_skill_removes_shared_package_and_all_links(self) -> None:
        with AppTestHarness(fixture_factory=seed_delete_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")

            result = harness.post_json(f"/api/skills/{shared_entry['skillRef']}/delete")

            self.assertTrue(result["ok"])
            self.assertFalse((harness.spec.skills_store_root / "shared-audit").exists())
            self.assertFalse((harness.spec.codex_root / "shared-audit").exists())
            self.assertFalse((harness.spec.claude_root / "shared-audit").exists())
            self.assertFalse((harness.spec.opencode_root / "shared-audit").exists())
            self.assertFalse((harness.spec.hermes_skills_root / "harnessam" / "shared-audit").exists())

            refreshed = harness.get_json("/api/skills")
            self.assertNotIn(shared_entry["skillRef"], [row["skillRef"] for row in refreshed["rows"]])

    def test_delete_locally_modified_managed_skill_is_allowed(self) -> None:
        with AppTestHarness(fixture_factory=seed_local_changes_fixture) as harness:
            skills = harness.get_json("/api/skills")
            audit = next(row for row in skills["rows"] if row["name"] == "Audit Skill")

            result = harness.post_json(f"/api/skills/{audit['skillRef']}/delete")

            self.assertTrue(result["ok"])
            self.assertFalse((harness.spec.skills_store_root / "audit-skill").exists())

    def test_delete_unmanaged_skill_removes_harness_copies(self) -> None:
        with AppTestHarness(mixed=True) as harness:
            skills = harness.get_json("/api/skills")
            unmanaged = next(row for row in skills["rows"] if row["name"] == "Trace Lens")
            detail = harness.get_json(f"/api/skills/{unmanaged['skillRef']}")

            self.assertTrue(unmanaged["actions"]["canDelete"])
            result = harness.post_json(f"/api/skills/{unmanaged['skillRef']}/delete")

            self.assertTrue(result["ok"])
            for location in detail["locations"]:
                if location["kind"] == "harness" and location["scope"] != "plugin" and location["path"]:
                    self.assertFalse(Path(location["path"]).exists())
            refreshed = harness.get_json("/api/skills")
            self.assertNotIn(unmanaged["skillRef"], [row["skillRef"] for row in refreshed["rows"]])

    def test_delete_refuses_to_touch_disabled_harness_bindings(self) -> None:
        with AppTestHarness(fixture_factory=seed_delete_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")
            harness.put_json("/api/settings/harnesses/opencode/support", {"enabled": False})

            result = harness.post_json(f"/api/skills/{shared_entry['skillRef']}/delete", expected_status=409)

            self.assertIn("disabled harnesses still have bindings", result["error"])
            self.assertTrue((harness.spec.skills_store_root / "shared-audit").is_dir())
            self.assertTrue((harness.spec.opencode_root / "shared-audit").exists())

    def test_delete_removes_identical_real_directory_copy(self) -> None:
        def seed(spec):
            seed_shared_only_fixture(spec)
            target = spec.skills_store_root / "shared-audit"
            (spec.codex_root / "shared-audit").symlink_to(target)
            shutil.copytree(target, spec.claude_root / "shared-audit")

        with AppTestHarness(fixture_factory=seed) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")

            result = harness.post_json(f"/api/skills/{shared_entry['skillRef']}/delete")

            self.assertTrue(result["ok"])
            self.assertFalse((harness.spec.skills_store_root / "shared-audit").exists())
            self.assertFalse((harness.spec.codex_root / "shared-audit").exists())
            self.assertFalse((harness.spec.claude_root / "shared-audit").exists())

    def test_delete_aborts_before_mutation_when_any_target_is_real_directory(self) -> None:
        with AppTestHarness(fixture_factory=seed_delete_preflight_failure_fixture) as harness:
            skills = harness.get_json("/api/skills")
            shared_entry = next(row for row in skills["rows"] if row["name"] == "Shared Audit")

            result = harness.post_json(f"/api/skills/{shared_entry['skillRef']}/delete", expected_status=409)

            self.assertIn("not a symlink", result["error"])
            self.assertTrue((harness.spec.skills_store_root / "shared-audit").is_dir())
            self.assertTrue((harness.spec.codex_root / "shared-audit").is_symlink())
            self.assertTrue((harness.spec.claude_root / "shared-audit").is_dir())

    def test_concurrent_inventory_read_during_auto_adopt_is_not_stale(self) -> None:
        """A reader that arrives mid-adoption must wait, not skip reconciliation.

        The reentrancy guard that keeps auto-adopt from recursing into itself is
        per-thread. If it were a plain instance flag, this second reader would see
        the first thread's in-flight reconcile, skip its own, and return a snapshot
        of the store taken before adoption finished — reporting the skill as
        unmanaged while it was already being adopted.
        """
        with AppTestHarness(fixture_factory=seed_auto_adopt_skill_fixture) as harness:
            harness.put_json("/api/settings/auto-adopt/skills", {"enabled": True})
            queries = harness.container.skills_queries
            mutations = harness.container.skills_mutations

            adoption_started = threading.Event()
            release_adoption = threading.Event()
            original_manage_entry = mutations.manage_entry

            def blocking_manage_entry(entry):
                adoption_started.set()
                self.assertTrue(release_adoption.wait(timeout=30), "adoption was never released")
                return original_manage_entry(entry)

            mutations.manage_entry = blocking_manage_entry  # type: ignore[method-assign]
            self.addCleanup(setattr, mutations, "manage_entry", original_manage_entry)

            results: dict[str, SkillInventory] = {}

            def read_inventory(key: str) -> None:
                results[key] = queries.inventory()

            adopter = threading.Thread(target=read_inventory, args=("adopter",))
            adopter.start()
            self.addCleanup(adopter.join, 30)
            self.assertTrue(adoption_started.wait(timeout=30), "auto-adopt never started")

            reader = threading.Thread(target=read_inventory, args=("reader",))
            reader.start()
            self.addCleanup(reader.join, 30)
            # Registered last so it runs first: a failed assertion below must not leave
            # the adopter parked on its 30s release timeout.
            self.addCleanup(release_adoption.set)

            # The concurrent reader must block behind the adoption lock rather than
            # returning a snapshot from the middle of the adoption.
            reader.join(timeout=2)
            self.assertTrue(reader.is_alive(), "concurrent reader returned mid-adoption")

            release_adoption.set()
            adopter.join(timeout=30)
            reader.join(timeout=30)
            self.assertFalse(adopter.is_alive())
            self.assertFalse(reader.is_alive())

            for key in ("adopter", "reader"):
                entry = next(
                    (item for item in results[key].entries if item.name == "Auto Local"),
                    None,
                )
                if entry is None:
                    self.fail(f"{key} did not see the skill at all")
                self.assertEqual(entry.kind, "managed", f"{key} read a stale inventory")


if __name__ == "__main__":
    unittest.main()
