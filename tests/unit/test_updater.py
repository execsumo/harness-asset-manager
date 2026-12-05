from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from harness_asset_manager import __version__
from harness_asset_manager.application.projects.write_settings import (
    ProjectWriteOptions,
)
from harness_asset_manager.cli.main import main
from harness_asset_manager.env_names import (
    RELEASE_BASE_URL_ENV,
    UPDATE_API_URL_ENV,
)
from harness_asset_manager.runtime.state import (
    MANAGED_PROJECT_WRITES_ENV,
    RuntimeLaunchOptions,
    RuntimeState,
)
from harness_asset_manager.runtime.updater import (
    UpdateError,
    _restart_daemon_if_running,
    _safe_extract_tar_gz,
    detect_install_channel,
    normalize_version,
    parse_semver,
    perform_update,
    resolve_release_target,
    resolve_standalone_paths,
)


def _build_release_tarball(
    *,
    version_output: str = "harness-asset-manager 0.7.0",
    exit_code: int = 0,
    extra_files: dict[str, str] | None = None,
) -> tuple[bytes, str]:
    buf = io.BytesIO()
    script = (
        "#!/usr/bin/env sh\n"
        f'printf "%s\\n" "{version_output}"\n'
        f"exit {exit_code}\n"
    ).encode("utf-8")
    with tarfile.open(fileobj=buf, mode="w:gz") as archive:
        dir_info = tarfile.TarInfo("harness-asset-manager")
        dir_info.type = tarfile.DIRTYPE
        dir_info.mode = 0o755
        archive.addfile(dir_info)

        bin_info = tarfile.TarInfo("harness-asset-manager/harness-asset-manager")
        bin_info.size = len(script)
        bin_info.mode = 0o755
        archive.addfile(bin_info, io.BytesIO(script))

        for rel_path, content in (extra_files or {}).items():
            raw = content.encode("utf-8")
            info = tarfile.TarInfo(f"harness-asset-manager/{rel_path}")
            info.size = len(raw)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(raw))

    payload = buf.getvalue()
    digest = hashlib.sha256(payload).hexdigest()
    return payload, digest


class _LocalReleaseServer:
    def __init__(self, *, tag_name: str, target: str, tarball: bytes, sha256_text: str) -> None:
        artifact = f"harness-asset-manager-{tag_name}-{target}.tar.gz"
        routes: dict[str, tuple[int, str, bytes]] = {}
        server_ref: list[ThreadingHTTPServer] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/releases/latest":
                    port = server_ref[0].server_address[1]
                    body = json.dumps(
                        {
                            "tag_name": tag_name,
                            "assets": [
                                {
                                    "name": artifact,
                                    "browser_download_url": f"http://127.0.0.1:{port}/{artifact}",
                                },
                                {
                                    "name": f"{artifact}.sha256",
                                    "browser_download_url": f"http://127.0.0.1:{port}/{artifact}.sha256",
                                },
                            ],
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                item = routes.get(self.path)
                if item is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                code, ctype, data = item
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server_ref.append(self.server)
        port = self.server.server_address[1]
        routes[f"/{artifact}"] = (200, "application/gzip", tarball)
        routes[f"/{artifact}.sha256"] = (200, "text/plain", sha256_text.encode("utf-8"))
        self.base_url = f"http://127.0.0.1:{port}"
        self.latest_url = f"{self.base_url}/releases/latest"
        self.artifact_name = artifact
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> "_LocalReleaseServer":
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5.0)


class UpdaterTests(unittest.TestCase):
    def test_version_parsing_and_target_mapping(self) -> None:
        self.assertEqual(normalize_version("v0.6.0"), "0.6.0")
        self.assertEqual(normalize_version(" 0.7.1-rc.2+build1 "), "0.7.1-rc.2")
        self.assertGreater(parse_semver("0.7.0"), parse_semver("0.7.0-rc.1"))
        self.assertGreater(parse_semver("0.7.0-rc.10"), parse_semver("0.7.0-rc.2"))
        self.assertGreater(parse_semver("v0.10.0"), parse_semver("v0.6.9"))

        for bad in ("", "latest", "../evil", "v0.6", "0.6.0/extra", "0.6.0-rc..1"):
            with self.assertRaises(UpdateError):
                normalize_version(bad)

        self.assertEqual(resolve_release_target("Darwin", "arm64"), "darwin-arm64")
        self.assertEqual(resolve_release_target("Darwin", "x86_64"), "darwin-x64")
        self.assertEqual(resolve_release_target("Linux", "amd64"), "linux-x64")
        self.assertEqual(resolve_release_target("Linux", "aarch64"), "linux-arm64")
        with self.assertRaises(UpdateError):
            resolve_release_target("Windows", "x86_64")

    def test_detect_install_channel_and_standalone_paths(self) -> None:
        self.assertEqual(detect_install_channel(frozen=False, executable="/usr/bin/python3"), "source")
        self.assertEqual(
            detect_install_channel(
                frozen=True,
                executable="/home/u/.local/lib/harness-asset-manager/v0.6.0/harness-asset-manager",
            ),
            "standalone",
        )
        self.assertEqual(
            detect_install_channel(
                frozen=True,
                executable="/opt/homebrew/Cellar/harness-asset-manager/0.6.0/libexec/harness-asset-manager",
            ),
            "homebrew",
        )
        self.assertEqual(
            detect_install_channel(
                frozen=True,
                executable="/usr/local/lib/node_modules/@execsumo/harness-asset-manager/vendor/harness-asset-manager/harness-asset-manager",
            ),
            "npm",
        )

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            install_root = home / ".local" / "lib" / "harness-asset-manager"
            ver_dir = install_root / "v0.6.0"
            ver_dir.mkdir(parents=True)
            exe = ver_dir / "harness-asset-manager"
            exe.write_text("#!/bin/sh\n", encoding="utf-8")
            custom_bin = root / "custom-bin"
            custom_bin.mkdir(parents=True)
            ham_link = custom_bin / "ham"
            ham_link.symlink_to(exe)

            got_install, got_bin = resolve_standalone_paths(
                executable=exe,
                argv0=str(ham_link),
                home=home,
            )
            self.assertEqual(got_install, install_root)
            self.assertEqual(got_bin, custom_bin)

    def test_safe_extract_blocks_path_and_symlink_traversal(self) -> None:
        cases = []

        # 1. Parent directory escape
        b1 = io.BytesIO()
        with tarfile.open(fileobj=b1, mode="w:gz") as arc:
            info = tarfile.TarInfo("../escape.txt")
            data = b"pwn"
            info.size = len(data)
            arc.addfile(info, io.BytesIO(data))
        cases.append(b1.getvalue())

        # 2. Absolute member path
        b2 = io.BytesIO()
        with tarfile.open(fileobj=b2, mode="w:gz") as arc:
            info = tarfile.TarInfo("/etc/evil")
            data = b"pwn"
            info.size = len(data)
            arc.addfile(info, io.BytesIO(data))
        cases.append(b2.getvalue())

        # 3. Escaping symlink
        b3 = io.BytesIO()
        with tarfile.open(fileobj=b3, mode="w:gz") as arc:
            info = tarfile.TarInfo("harness-asset-manager/bad-link")
            info.type = tarfile.SYMTYPE
            info.linkname = "../../../../etc/passwd"
            arc.addfile(info)
        cases.append(b3.getvalue())

        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for idx, payload in enumerate(cases):
                tb = tmp_path / f"bad-{idx}.tar.gz"
                tb.write_bytes(payload)
                with self.assertRaises(UpdateError):
                    _safe_extract_tar_gz(tb, tmp_path / f"dest-{idx}")

    def test_standalone_update_check_install_prune_force_and_errors(self) -> None:
        target = resolve_release_target()
        tarball, digest = _build_release_tarball(
            version_output="harness-asset-manager 0.7.0",
            extra_files={"LICENSE": "MIT\n"},
        )
        with _LocalReleaseServer(
            tag_name="v0.7.0",
            target=target,
            tarball=tarball,
            sha256_text=f"{digest}  harness-asset-manager-v0.7.0-{target}.tar.gz\n",
        ) as srv:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                install_root = root / "install"
                bin_dir = root / "bin"
                bin_dir.mkdir(parents=True)
                for old_tag in ("v0.3.0", "v0.4.0", "v0.5.0", "v0.6.0"):
                    d = install_root / old_tag
                    d.mkdir(parents=True)
                    (d / "harness-asset-manager").write_text("#!/bin/sh\necho old\n", encoding="utf-8")
                current_exe = install_root / "v0.6.0" / "harness-asset-manager"
                (bin_dir / "ham").symlink_to(current_exe)

                env = {
                    "HOME": str(root / "home"),
                    "PATH": os.environ.get("PATH", ""),
                    UPDATE_API_URL_ENV: srv.latest_url,
                }

                # 1. Check only
                checked = perform_update(
                    current_version="0.6.0",
                    check_only=True,
                    restart=False,
                    install_dir=install_root,
                    bin_dir=bin_dir,
                    env=env,
                    frozen=True,
                    executable=current_exe,
                )
                self.assertTrue(checked.check_only)
                self.assertFalse(checked.updated)
                self.assertFalse(checked.up_to_date)
                self.assertEqual(checked.target_version, "0.7.0")
                self.assertFalse((install_root / "v0.7.0").exists())

                # 2. Full install 0.6.0 -> 0.7.0
                installed = perform_update(
                    current_version="0.6.0",
                    restart=False,
                    install_dir=install_root,
                    bin_dir=bin_dir,
                    env=env,
                    frozen=True,
                    executable=current_exe,
                )
                self.assertTrue(installed.updated)
                self.assertFalse(installed.up_to_date)
                self.assertEqual(installed.target_version, "0.7.0")
                v070_bin = install_root / "v0.7.0" / "harness-asset-manager"
                self.assertTrue(v070_bin.is_file())
                for name in ("ham", "harnessam", "harness-asset-manager"):
                    link = bin_dir / name
                    self.assertTrue(link.is_symlink())
                    self.assertEqual(link.resolve(), v070_bin.resolve())

                # Verify old version pruning kept v0.7.0, v0.6.0 (active), v0.5.0, v0.4.0 and removed v0.3.0
                self.assertFalse((install_root / "v0.3.0").exists())
                self.assertTrue((install_root / "v0.6.0").exists())
                self.assertTrue((install_root / "v0.5.0").exists())
                self.assertTrue((install_root / "v0.4.0").exists())

                # 3. Already up to date short-circuit
                noop = perform_update(
                    current_version="0.7.0",
                    restart=False,
                    install_dir=install_root,
                    bin_dir=bin_dir,
                    env=env,
                    frozen=True,
                    executable=v070_bin,
                )
                self.assertFalse(noop.updated)
                self.assertTrue(noop.up_to_date)

                # 4. Explicit --version + --force reinstall
                forced = perform_update(
                    current_version="0.7.0",
                    target_version="v0.7.0",
                    force=True,
                    restart=False,
                    install_dir=install_root,
                    bin_dir=bin_dir,
                    env={**env, RELEASE_BASE_URL_ENV: srv.base_url},
                    frozen=True,
                    executable=v070_bin,
                )
                self.assertTrue(forced.updated)
                self.assertEqual((bin_dir / "ham").resolve(), v070_bin.resolve())
                self.assertFalse(any(p.name.startswith(".backup-") for p in install_root.iterdir()))

        # 5. SHA-256 mismatch aborts before touching symlinks
        with _LocalReleaseServer(
            tag_name="v0.8.0",
            target=target,
            tarball=tarball,
            sha256_text="0" * 64 + "  bad\n",
        ) as bad_sha_srv:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                install_root = root / "install"
                install_root.mkdir()
                bin_dir = root / "bin"
                bin_dir.mkdir()
                existing_target = root / "existing-bin"
                existing_target.write_text("#!/bin/sh\necho old\n", encoding="utf-8")
                (bin_dir / "ham").symlink_to(existing_target)
                with self.assertRaises(UpdateError) as ctx:
                    perform_update(
                        current_version="0.6.0",
                        restart=False,
                        install_dir=install_root,
                        bin_dir=bin_dir,
                        env={"HOME": str(root), UPDATE_API_URL_ENV: bad_sha_srv.latest_url},
                        frozen=True,
                        executable=existing_target,
                    )
                self.assertIn("checksum mismatch", str(ctx.exception))
                self.assertEqual((bin_dir / "ham").resolve(), existing_target.resolve())
                self.assertFalse((install_root / "v0.8.0").exists())

        # 6. Failing smoke check aborts before touching symlinks & cleans staging
        bad_bin_tarball, bad_bin_digest = _build_release_tarball(
            version_output="wrong-output",
            exit_code=0,
        )
        with _LocalReleaseServer(
            tag_name="v0.8.0",
            target=target,
            tarball=bad_bin_tarball,
            sha256_text=f"{bad_bin_digest}  bad\n",
        ) as bad_smoke_srv:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                install_root = root / "install"
                install_root.mkdir()
                bin_dir = root / "bin"
                bin_dir.mkdir()
                existing_target = root / "existing-bin"
                existing_target.write_text("#!/bin/sh\necho old\n", encoding="utf-8")
                (bin_dir / "ham").symlink_to(existing_target)
                with self.assertRaises(UpdateError) as ctx:
                    perform_update(
                        current_version="0.6.0",
                        restart=False,
                        install_dir=install_root,
                        bin_dir=bin_dir,
                        env={"HOME": str(root), UPDATE_API_URL_ENV: bad_smoke_srv.latest_url},
                        frozen=True,
                        executable=existing_target,
                    )
                self.assertIn("smoke check", str(ctx.exception))
                self.assertEqual((bin_dir / "ham").resolve(), existing_target.resolve())
                self.assertEqual(list(install_root.iterdir()), [])

    def test_daemon_restart_preserves_effective_binding_and_project_write_flags(self) -> None:
        state = RuntimeState(
            pid=424242, host="0.0.0.0", port=8123, base_url="http://0.0.0.0:8123",
            version="0.6.1", executable="/bin/ham", started_at=1.0,
            launch=RuntimeLaunchOptions(
                project_writes=ProjectWriteOptions(enable_project_user_imports=True),
                allow_remote=True, trusted_hosts=("machine.example.test",),
                frontend_dist="/fixture/dist", store_dir="/fixture/store",
                tailnet=False, tailnet_port=8124, hermes_compat=False,
            ),
        )
        with (
            mock.patch("harness_asset_manager.runtime.updater.load_runtime_state", return_value=state),
            mock.patch("harness_asset_manager.runtime.updater.is_owned_runtime_process", return_value=True),
            mock.patch("harness_asset_manager.runtime.updater.terminate_process"),
            mock.patch("harness_asset_manager.runtime.updater.clear_runtime_state"),
            mock.patch("harness_asset_manager.runtime.updater.subprocess.run", return_value=subprocess.CompletedProcess([], 0)) as run,
        ):
            self.assertEqual(_restart_daemon_if_running(
                env={}, restart_executable="/updated/ham", state_dir=None,
            ), (True, None))
        self.assertEqual(run.call_args.args[0], [
            "/updated/ham", "start", "--host", "0.0.0.0", "--port", "8123", "--no-open-browser",
            "--allow-remote", "--trusted-host", "machine.example.test", "--frontend-dist", "/fixture/dist",
            "--store-dir", "/fixture/store", "--no-tailnet", "--tailnet-port", "8124", "--no-hermes-compat",
            "--enable-project-user-imports",
        ])
        self.assertEqual(json.loads(run.call_args.kwargs["env"][MANAGED_PROJECT_WRITES_ENV]), {
            "enable_project_transfers": False,
            "enable_project_user_imports": True,
            "enable_project_preference_copies": False,
        })

    def test_daemon_restart_and_other_channels_and_cli_update(self) -> None:
        target = resolve_release_target()
        tarball, digest = _build_release_tarball(version_output="harness-asset-manager 0.7.0")
        with _LocalReleaseServer(
            tag_name="v0.7.0",
            target=target,
            tarball=tarball,
            sha256_text=f"{digest}  ok\n",
        ) as srv:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                install_root = root / "install"
                bin_dir = root / "bin"
                state_dir = root / "state"
                env = {
                    "HOME": str(root / "home"),
                    "PATH": os.environ.get("PATH", ""),
                    UPDATE_API_URL_ENV: srv.latest_url,
                }
                running_state = RuntimeState(
                    pid=424242,
                    host="127.0.0.1",
                    port=8123,
                    base_url="http://127.0.0.1:8123",
                    version="0.6.0",
                    executable=str(install_root / "v0.6.0" / "harness-asset-manager"),
                    started_at=1.0,
                )

                real_run = subprocess.run
                started_cmds: list[list[str]] = []

                def fake_run(cmd, *args, **kwargs):
                    if len(cmd) >= 2 and cmd[1] == "start":
                        started_cmds.append(list(cmd))
                        return subprocess.CompletedProcess(cmd, 0, stdout="started\n", stderr="")
                    return real_run(cmd, *args, **kwargs)

                with (
                    mock.patch("harness_asset_manager.runtime.updater.load_runtime_state", return_value=running_state),
                    mock.patch("harness_asset_manager.runtime.updater.is_owned_runtime_process", return_value=True),
                    mock.patch("harness_asset_manager.runtime.updater.terminate_process") as term_mock,
                    mock.patch("harness_asset_manager.runtime.updater.clear_runtime_state") as clear_mock,
                    mock.patch("harness_asset_manager.runtime.updater.subprocess.run", side_effect=fake_run),
                ):
                    res = perform_update(
                        current_version="0.6.0",
                        restart=True,
                        state_dir=str(state_dir),
                        install_dir=install_root,
                        bin_dir=bin_dir,
                        env=env,
                        frozen=True,
                        executable=running_state.executable,
                    )

                self.assertTrue(res.updated)
                self.assertTrue(res.restarted)
                term_mock.assert_called_once_with(424242)
                clear_mock.assert_called_once()
                self.assertEqual(len(started_cmds), 1)
                self.assertEqual(
                    started_cmds[0],
                    [
                        str(install_root / "v0.7.0" / "harness-asset-manager"),
                        "start",
                        "--host",
                        "127.0.0.1",
                        "--port",
                        "8123",
                        "--no-open-browser",
                        "--state-dir",
                        str(state_dir),
                    ],
                )

            # Homebrew channel
            brew_cmds: list[list[str]] = []

            def fake_brew(cmd: list[str], _env: dict[str, str]) -> subprocess.CompletedProcess[str]:
                brew_cmds.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout="Upgraded\n", stderr="")

            brew_res = perform_update(
                current_version="0.6.0",
                restart=False,
                env={UPDATE_API_URL_ENV: srv.latest_url},
                frozen=True,
                executable="/opt/homebrew/Cellar/harness-asset-manager/0.6.0/libexec/harness-asset-manager",
                homebrew_runner=fake_brew,
            )
            self.assertTrue(brew_res.updated)
            self.assertEqual(brew_res.channel, "homebrew")
            self.assertEqual(brew_cmds, [["brew", "upgrade", "harness-asset-manager"]])

            # Source & npm channels allow check_only=True and raise UpdateError otherwise
            for chan, exe in (
                ("source", "/usr/bin/python3"),
                ("npm", "/usr/local/lib/node_modules/@execsumo/harness-asset-manager/vendor/harness-asset-manager/harness-asset-manager"),
            ):
                frozen = chan == "npm"
                checked = perform_update(
                    current_version="0.6.0",
                    check_only=True,
                    env={UPDATE_API_URL_ENV: srv.latest_url},
                    frozen=frozen,
                    executable=exe,
                )
                self.assertEqual(checked.channel, chan)
                self.assertTrue(checked.check_only)
                with self.assertRaises(UpdateError):
                    perform_update(
                        current_version="0.6.0",
                        check_only=False,
                        env={UPDATE_API_URL_ENV: srv.latest_url},
                        frozen=frozen,
                        executable=exe,
                    )

            # CLI `update --check --json` and error path
            with mock.patch.dict(
                "os.environ",
                {UPDATE_API_URL_ENV: srv.latest_url},
            ):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = main(["update", "--check", "--json"])
                self.assertEqual(code, 0, msg=err.getvalue())
                payload = json.loads(out.getvalue())
                self.assertEqual(payload["channel"], "source")
                self.assertEqual(payload["currentVersion"], __version__)
                self.assertEqual(payload["targetVersion"], "0.7.0")

                # Non-check on source checkout exits 1 cleanly
                out2, err2 = io.StringIO(), io.StringIO()
                with redirect_stdout(out2), redirect_stderr(err2):
                    code2 = main(["update"])
                self.assertEqual(code2, 1)
                self.assertIn("source checkout", err2.getvalue())

    def test_install_sh_installs_and_links_ham_and_aliases(self) -> None:
        if shutil.which("curl") is None:
            self.skipTest("curl is required for install.sh integration test")
        target = resolve_release_target()
        tarball, digest = _build_release_tarball(version_output="harness-asset-manager 0.7.0")
        script_path = Path(__file__).resolve().parents[2] / "scripts" / "install.sh"
        with _LocalReleaseServer(
            tag_name="v0.7.0",
            target=target,
            tarball=tarball,
            sha256_text=f"{digest}  ok\n",
        ) as srv:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                install_dir = root / "install"
                bin_dir = root / "bin"
                proc = subprocess.run(
                    [
                        "bash",
                        str(script_path),
                        "--install-dir",
                        str(install_dir),
                        "--bin-dir",
                        str(bin_dir),
                    ],
                    env={
                        **os.environ,
                        "HOME": str(root / "home"),
                        "HAM_UPDATE_API_URL": srv.latest_url,
                        "HAM_RELEASE_BASE_URL": srv.base_url,
                    },
                    check=False,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
                for name in ("ham", "harnessam", "harness-asset-manager"):
                    cmd = bin_dir / name
                    self.assertTrue(cmd.is_symlink(), msg=f"missing symlink {name}")
                    out = subprocess.run(
                        [str(cmd), "--version"],
                        check=True,
                        capture_output=True,
                        text=True,
                    ).stdout.strip()
                    self.assertEqual(out, "harness-asset-manager 0.7.0")


if __name__ == "__main__":
    unittest.main()
