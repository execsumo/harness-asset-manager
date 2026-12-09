from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

from tests.unit.test_project_registry import git


@unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires native guarded publication")
class ProjectSyncCliTests(unittest.TestCase):
    def test_sync_and_adopt_preview_by_default_and_write_only_after_confirmation(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = root / "state"
            env = {**os.environ, "HOME": str(root)}

            def cli(*args: str, status: int = 0) -> subprocess.CompletedProcess[str]:
                result = subprocess.run(
                    [sys.executable, "-m", "harness_asset_manager", *args, "--state-dir", str(state)],
                    env=env, capture_output=True, text=True, timeout=30, check=False,
                )
                self.assertEqual(result.returncode, status, result.stderr)
                return result

            project = root / "project"
            project.mkdir()
            git(project, "init", "-q")
            cli("projects", "list", status=1)
            cli("start", "--port", "0", "--no-open-browser", "--no-tailnet", "--no-hermes-compat",
                "--enable-project-transfers", "--enable-project-user-imports")
            try:
                base_url = json.loads((state / "runtime.json").read_text())["base_url"]
                data = json.dumps({"root": str(project), "name": "Sample", "enabledHarnesses": ["claude"]}).encode()
                with urlopen(Request(f"{base_url}/api/projects", data, {"Content-Type": "application/json"}), timeout=5) as response:
                    self.assertEqual(response.status, 201)
                self.assertEqual(json.loads(cli("projects", "list").stdout)["projects"][0]["name"], "Sample")
                source = state / "agents/demo.md"
                source.parent.mkdir(exist_ok=True)
                initial = "---\nname: Demo\ndescription: Test agent\n---\nInitial code review.\n"
                source.write_text(initial)
                installed = project / ".claude/agents/demo.md"
                install = ("projects", "install", "Sample", "agents", "demo")
                self.assertEqual(json.loads(cli(*install).stdout)["effect"], "create")
                self.assertFalse(installed.exists())
                cli(*install, "--apply", status=1)
                self.assertFalse(installed.exists())
                cli(*install, "--apply", "--yes")
                self.assertEqual(installed.read_text(), initial)

                updated = initial.replace("Initial", "Updated")
                source.write_text(updated)
                sync = ("projects", "sync", "Sample", "agents", "demo")
                self.assertEqual(json.loads(cli(*sync).stdout)["effect"], "replace")
                self.assertEqual(installed.read_text(), initial)
                cli(*sync, "--apply", "--yes")
                self.assertEqual(installed.read_text(), updated)
                self.assertEqual(json.loads(cli(*sync).stdout)["sourceStatus"], "current")
                installed.write_text(initial)
                restore = ("projects", "restore", "Sample", "agents", "demo")
                self.assertEqual(json.loads(cli(*restore).stdout)["effect"], "replace")
                self.assertEqual(installed.read_text(), initial)
                cli(*restore, "--apply", "--yes")
                self.assertEqual(installed.read_text(), updated)

                original_project_asset = project / ".claude/agents/original.md"
                original_project_asset.write_text(initial)
                adopt = ("projects", "adopt", "Sample", "agents", "original")
                cli(*adopt, "--as", "demo", status=1)
                self.assertEqual(source.read_text(), updated)
                self.assertEqual(json.loads(cli(*adopt).stdout)["effect"], "create")
                self.assertFalse((state / "agents/original.md").exists())
                cli(*adopt, "--apply", "--yes")
                self.assertEqual((state / "agents/original.md").read_text(), initial)
                self.assertEqual(original_project_asset.read_text(), initial)
            finally:
                cli("stop")
