from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from tests.support.fake_home import create_fake_home_spec


class CliRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform in {"darwin", "linux"}, "requires native guarded publication")
    def test_project_write_preferences_survive_start_without_restarting_running_daemon(self) -> None:
        with TemporaryDirectory(prefix="harnessam-cli-") as temp_dir:
            root = Path(temp_dir).resolve()  # Guarded imports require direct paths (macOS /var is a symlink).
            spec = create_fake_home_spec(root)
            state_dir = root / "runtime-state"
            env = {**os.environ, **spec.env()}

            def cli(command: str, *args: str) -> subprocess.CompletedProcess[str]:
                result = subprocess.run(
                    [sys.executable, "-m", "harness_asset_manager", command, "--state-dir", str(state_dir), *args],
                    cwd=Path(__file__).resolve().parents[2], env=env, capture_output=True, text=True, timeout=25,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return result

            def state() -> dict:
                return json.loads((state_dir / "runtime.json").read_text(encoding="utf-8"))

            def capabilities() -> dict:
                with urlopen(f"{state()['base_url']}/api/projects/write-settings", timeout=5) as response:
                    return json.load(response)

            start_flags = ("--port", "0", "--no-open-browser", "--no-tailnet", "--no-hermes-compat")
            self.assertTrue(all(value is False for value in json.loads(cli("project-writes").stdout).values()))
            self.assertFalse(state_dir.with_name("runtime-state-local").exists())

            try:
                first = cli("project-writes", "--enable-project-transfers")
                self.assertEqual(list(json.loads(first.stdout).values()), [True, False, False])
                cli("start", *start_flags)
                initial_pid = state()["pid"]
                self.assertEqual([item["reason"] for item in capabilities().values()], ["available", "disabled", "disabled"])

                cli("project-writes", "--disable-project-transfers", "--enable-project-preference-copies")
                self.assertIn("already running", cli("start", *start_flags, "--enable-project-user-imports").stdout)
                self.assertEqual(state()["pid"], initial_pid)
                pending = capabilities()
                self.assertEqual((pending["transfers"]["available"], pending["transfers"]["reason"]), (True, "restart_required"))
                self.assertEqual((pending["preferenceCopies"]["available"], pending["preferenceCopies"]["reason"]),
                                 (False, "restart_required"))

                # Simulate a packaged executable upgrade while this process is still owned.
                old_state = state()
                recorded = {**old_state, "executable": str(state_dir / "old-release" / "ham")}
                (state_dir / "runtime.json").write_text(json.dumps(recorded), encoding="utf-8")
                self.assertIn("older harness-asset-manager process", cli("start", *start_flags).stdout)
                self.assertNotEqual(state()["pid"], initial_pid)
                self.assertEqual(state()["base_url"], old_state["base_url"])
                self.assertEqual(state()["launch"], old_state["launch"])
                self.assertEqual(capabilities(), pending)

                cli("stop")
                cli("start", *start_flags, "--enable-project-transfers", "--disable-project-preference-copies")
                overridden = capabilities()
                self.assertTrue(overridden["transfers"]["available"])
                self.assertFalse(overridden["preferenceCopies"]["available"])
                self.assertEqual(list(json.loads(cli("project-writes").stdout).values()), [False, False, True])

                cli("stop")
                cli("start", *start_flags)
                self.assertEqual([item["available"] for item in capabilities().values()], [False, False, True])
                self.assertFalse((state_dir / "project-write-settings.json").exists())
                self.assertTrue((state_dir.with_name("runtime-state-local") / "project-write-settings.json").is_file())
            finally:
                cli("stop")

    def test_start_status_and_stop_manage_one_owned_instance(self) -> None:
        with TemporaryDirectory(prefix="harnessam-cli-") as temp_dir:
            spec = create_fake_home_spec(Path(temp_dir))
            state_dir = Path(temp_dir) / "runtime-state"
            env = dict(os.environ)
            env.update(spec.env())

            start = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "harness_asset_manager",
                    "start",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "0",
                    "--state-dir",
                    str(state_dir),
                    "--no-open-browser",
                    "--no-tailnet",
                ],
                cwd=Path(__file__).resolve().parents[2],
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(start.returncode, 0, start.stderr)

            runtime_state = json.loads((state_dir / "runtime.json").read_text(encoding="utf-8"))
            with urlopen(f"{runtime_state['base_url']}/api/health") as response:
                self.assertEqual(response.status, 200)

            status = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "harness_asset_manager",
                    "status",
                    "--state-dir",
                    str(state_dir),
                ],
                cwd=Path(__file__).resolve().parents[2],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(status.returncode, 0, status.stderr)
            self.assertIn(runtime_state["base_url"], status.stdout)

            token_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "harness_asset_manager",
                    "token",
                    "--state-dir",
                    str(state_dir),
                ],
                cwd=Path(__file__).resolve().parents[2],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(token_proc.returncode, 0, token_proc.stderr)
            token = token_proc.stdout.strip()
            self.assertTrue(len(token) > 20)

            # Rotating token works via CLI
            rotate_proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "harness_asset_manager",
                    "token",
                    "--rotate",
                    "--state-dir",
                    str(state_dir),
                ],
                cwd=Path(__file__).resolve().parents[2],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(rotate_proc.returncode, 0, rotate_proc.stderr)
            new_token = rotate_proc.stdout.strip()
            self.assertNotEqual(token, new_token)

            restart = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "harness_asset_manager",
                    "start",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "0",
                    "--state-dir",
                    str(state_dir),
                    "--no-open-browser",
                    "--no-tailnet",
                ],
                cwd=Path(__file__).resolve().parents[2],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(restart.returncode, 0, restart.stderr)
            self.assertIn("already running", restart.stdout)

            stop = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "harness_asset_manager",
                    "stop",
                    "--state-dir",
                    str(state_dir),
                ],
                cwd=Path(__file__).resolve().parents[2],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(stop.returncode, 0, stop.stderr)
            self.assertFalse((state_dir / "runtime.json").exists())

            # Token is persistent in the store and readable even when stopped
            token_after_stop = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "harness_asset_manager",
                    "token",
                    "--state-dir",
                    str(state_dir),
                ],
                cwd=Path(__file__).resolve().parents[2],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(token_after_stop.returncode, 0)
            self.assertEqual(token_after_stop.stdout.strip(), new_token)

    def test_serve_refuses_non_loopback_host_without_allow_remote(self) -> None:
        with TemporaryDirectory(prefix="harnessam-cli-") as temp_dir:
            spec = create_fake_home_spec(Path(temp_dir))
            env = dict(os.environ)
            env.update(spec.env())

            refused = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "harness_asset_manager",
                    "serve",
                    "--host",
                    "0.0.0.0",
                    "--port",
                    "0",
                    "--state-dir",
                    str(Path(temp_dir) / "state"),
                    "--no-open-browser",
                    "--no-tailnet",
                ],
                cwd=Path(__file__).resolve().parents[2],
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(refused.returncode, 2)
            self.assertIn("--allow-remote", refused.stderr)


if __name__ == "__main__":
    unittest.main()
