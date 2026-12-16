import tempfile
import unittest
from pathlib import Path

from harness_asset_manager.application.agents.attachments import (
    agent_roster,
    skill_attachments,
)
from harness_asset_manager.application.agents.store import AgentStore
from tests.support.app_harness import AppTestHarness
from tests.support.fake_home import FakeHomeSpec, seed_skill_package


class TestAgentSkillAttachments(unittest.TestCase):
    def test_skill_attachments_inversion(self) -> None:
        with AppTestHarness() as harness:
            store_dir = harness.spec.agents_root
            store_dir.mkdir(parents=True, exist_ok=True)
            
            (store_dir / "agent1.md").write_text("---\nname: Agent 1\nskills:\n  - skill-a\n  - skill-b\n---\nbody")
            (store_dir / "agent2.md").write_text("---\nname: Agent 2\nrole: Reviewer\nskills:\n  - skill-b\n  - skill-c\n---\nbody")
            (store_dir / "agent3.md").write_text("---\nname: Agent 3\nskills: []\n---\nbody")
            
            store = AgentStore(store_dir, lambda _: [])
            attachments = skill_attachments(store)
            
            self.assertEqual(set(attachments.keys()), {"skill-a", "skill-b", "skill-c"})
            
            self.assertEqual(len(attachments["skill-a"]), 1)
            self.assertEqual(attachments["skill-a"][0].ref, "agent1")
            self.assertEqual(attachments["skill-a"][0].name, "Agent 1")
            self.assertIsNone(attachments["skill-a"][0].role)
            
            self.assertEqual(len(attachments["skill-b"]), 2)
            refs = {a.ref for a in attachments["skill-b"]}
            self.assertEqual(refs, {"agent1", "agent2"})
            
            self.assertEqual(len(attachments["skill-c"]), 1)
            self.assertEqual(attachments["skill-c"][0].ref, "agent2")
            self.assertEqual(attachments["skill-c"][0].role, "Reviewer")

    def test_skill_attachments_empty_store(self) -> None:
        with AppTestHarness() as harness:
            store = AgentStore(harness.spec.agents_root, lambda _: [])
            self.assertEqual(skill_attachments(store), {})

    def test_skill_attachments_malformed_agent(self) -> None:
        with AppTestHarness() as harness:
            store_dir = harness.spec.agents_root
            store_dir.mkdir(parents=True, exist_ok=True)
            
            (store_dir / "agent1.md").write_text("---\nname: Agent 1\nskills:\n  - skill-a\n---\nbody")
            (store_dir / "agent2.md").write_text("---\nbad_yaml: [\n---\nbody")
            
            store = AgentStore(store_dir, lambda _: [])
            attachments = skill_attachments(store)
            
            self.assertEqual(set(attachments.keys()), {"skill-a"})
            self.assertEqual(len(attachments["skill-a"]), 1)
            self.assertEqual(attachments["skill-a"][0].ref, "agent1")

    def test_agent_roster_lists_managed_agents_with_no_attachments(self) -> None:
        # Regression: the bulk popover's vocabulary must not come from the
        # attachment inversion. An agent with no `skills:` list is invisible to
        # skill_attachments, but must still be offerable as an attach target -
        # otherwise the very first attach is impossible.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "agents"
            root.mkdir(parents=True)
            (root / "no-skills.md").write_text("---\nname: No Skills\n---\nbody")
            (root / "has-skills.md").write_text("---\nname: Has Skills\nskills:\n  - skill-a\n---\nbody")
            store = AgentStore(root, lambda *args, **kwargs: None)

            self.assertEqual(skill_attachments(store).keys(), {"skill-a"})
            roster = agent_roster(store)
            self.assertEqual(
                [(a.ref, a.name) for a in roster],
                [("has-skills", "Has Skills"), ("no-skills", "No Skills")],
            )

    def test_agent_roster_empty_store(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = AgentStore(Path(tmp) / "missing", lambda *args, **kwargs: None)
            self.assertEqual(agent_roster(store), ())

    def test_skills_payload_carries_agent_options(self) -> None:
        # The page payload must expose the roster even when nothing is attached.
        with AppTestHarness() as harness:
            store_dir = harness.spec.agents_root
            store_dir.mkdir(parents=True, exist_ok=True)
            (store_dir / "lonely.md").write_text("---\nname: Lonely\n---\nbody")
            (store_dir / "scout.md").write_text("---\nname: Scout\nrole: Researcher\n---\nbody")

            payload = harness.get_json("/api/skills")
            self.assertIn("agentOptions", payload)
            self.assertIn(
                {"ref": "lonely", "name": "Lonely", "role": None},
                payload["agentOptions"],
            )
            self.assertIn(
                {"ref": "scout", "name": "Scout", "role": "Researcher"},
                payload["agentOptions"],
            )
            self.assertTrue(all(not row.get("agents") for row in payload["rows"]))

    def test_skills_list_and_detail_follow_external_agent_edits(self) -> None:
        def seed(spec: FakeHomeSpec) -> None:
            seed_skill_package(spec.skills_store_root, "skill-a", "Managed Skill")
            seed_skill_package(spec.claude_root, "skill-a", "Unrelated Local Skill")

        with AppTestHarness(fixture_factory=seed) as harness:
            agent = harness.spec.agents_root / "builder.md"
            empty = "---\nname: Builder\nrole: Engineer\nskills: []\n---\nbody\n"
            agent.write_text(empty, encoding="utf-8")
            skill_ref = "shared:skill-a"
            list_url = "/api/skills?snapshot=true"
            detail_url = f"/api/skills/{skill_ref}?snapshot=true"

            def assert_attachments(expected: list[dict[str, str]]) -> None:
                rows = harness.get_json(list_url)["rows"]
                self.assertEqual({row["slug"] for row in rows}, {"skill-a"})
                self.assertEqual(len(rows), 2)
                for row in rows:
                    self.assertEqual(row["agents"], expected if row["skillRef"] == skill_ref else [])
                self.assertEqual(harness.get_json(detail_url)["agents"], expected)

            assert_attachments([])
            agent.write_text(empty.replace("skills: []", "skills:\n  - skill-a\n  - missing"), encoding="utf-8")
            assert_attachments([{"ref": "builder", "name": "Builder", "role": "Engineer"}])
            agent.write_text(empty, encoding="utf-8")
            assert_attachments([])

    def test_get_skills_no_write_guarantee(self) -> None:
        with AppTestHarness() as harness:
            store_dir = harness.spec.agents_root
            store_dir.mkdir(parents=True, exist_ok=True)
            
            (store_dir / "agent1.md").write_text("---\nname: Agent 1\nskills:\n  - skill-a\n---\nbody")
            
            mtimes = {}
            for p in store_dir.glob("*.md"):
                mtimes[p] = p.stat().st_mtime

            journal_path = harness.container.paths.mutation_audit_path
            journal_content_before = journal_path.read_text() if journal_path.exists() else ""

            # Act
            response = harness.get_json("/api/skills")
            self.assertIn("rows", response)

            # Assert no writes
            for p in store_dir.glob("*.md"):
                self.assertEqual(p.stat().st_mtime, mtimes[p])
                
            journal_content_after = journal_path.read_text() if journal_path.exists() else ""
            self.assertEqual(journal_content_before, journal_content_after)
