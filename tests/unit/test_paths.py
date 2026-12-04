import os
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from harness_asset_manager.env_names import (
    ALL_ENV_NAMES,
    SETTINGS_PATH_ENV,
    STATE_DIR_ENV,
    STORE_DIR_ENV,
    legacy_name,
)
from harness_asset_manager.paths import APP_NAME, LEGACY_APP_NAME, resolve_app_paths
from harness_asset_manager.store_config import save_configured_store_dir


@contextmanager
def isolated_env(platform: str):
    """Pin sys.platform and clear inherited XDG/HOME so tests fully control env.

    Clears **both** spellings of every name we own: while the legacy SKILL_MANAGER_*
    fallback exists, clearing only the new name would let an inherited legacy var leak
    into a test that means to assert the default.
    """
    env_copy = os.environ.copy()
    for key in (
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "HOME",
        *ALL_ENV_NAMES,
    ):
        env_copy.pop(key, None)
    with mock.patch.object(sys, "platform", platform), mock.patch.dict("os.environ", env_copy, clear=True):
        yield


class ResolveAppPathsTests(unittest.TestCase):
    def test_macos_default_layout_collapses_to_dot_dir(self) -> None:
        with isolated_env("darwin"), TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            paths = resolve_app_paths({"HOME": str(home)})
            base = home / f".{APP_NAME}"
            self.assertEqual(paths.config_dir, base)
            self.assertEqual(paths.data_dir, base)
            self.assertEqual(paths.state_dir, base)
            self.assertEqual(paths.skills_store_root, base / "skills")
            self.assertEqual(paths.skills_store_manifest, base / "skills-manifest.json")
            self.assertEqual(paths.marketplace_cache_root, base / "marketplace")
            self.assertEqual(paths.mutation_audit_path, base / "audit.log")
            self.assertEqual(paths.asset_archive_path, base / "asset-archive.json")
            self.assertEqual(paths.settings_path, base / "settings.json")
            self.assertEqual(paths.slash_command_store_root, base / "slash-commands")
            self.assertEqual(paths.slash_command_commands_dir, base / "slash-commands" / "commands")
            self.assertEqual(paths.slash_command_sync_state_path, base / "slash-commands" / "sync-state.json")
            self.assertEqual(paths.runtime_state_path, base / "runtime.json")
            self.assertEqual(paths.server_log_path, base / "server.log")

    def test_macos_default_layout_falls_back_to_legacy_application_support_if_exists(self) -> None:
        with isolated_env("darwin"), TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            legacy_dir = home / "Library" / "Application Support" / LEGACY_APP_NAME
            legacy_dir.mkdir(parents=True)
            paths = resolve_app_paths({"HOME": str(home)})
            new_dir = home / f".{APP_NAME}"
            self.assertEqual(paths.config_dir, new_dir)
            self.assertEqual(paths.data_dir, new_dir)
            self.assertEqual(paths.state_dir, new_dir)
            self.assertTrue(new_dir.is_dir())
            self.assertTrue(legacy_dir.is_symlink())
            self.assertEqual(legacy_dir.resolve(), new_dir.resolve())

    def test_macos_default_layout_migrates_short_legacy_store(self) -> None:
        with isolated_env("darwin"), TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            legacy_dir = home / f".{LEGACY_APP_NAME}"
            legacy_dir.mkdir(parents=True)
            (legacy_dir / "skills").mkdir()
            (legacy_dir / "settings.json").write_text("{}", encoding="utf-8")

            paths = resolve_app_paths({"HOME": str(home)})

            new_dir = home / f".{APP_NAME}"
            self.assertEqual(paths.data_dir, new_dir)
            self.assertEqual((new_dir / "settings.json").read_text(encoding="utf-8"), "{}")
            self.assertTrue(legacy_dir.is_symlink())
            self.assertEqual(legacy_dir.resolve(), new_dir.resolve())

    def test_xdg_overrides_each_dir_independently(self) -> None:
        with isolated_env("darwin"), TemporaryDirectory() as temp:
            root = Path(temp)
            env = {
                "HOME": str(root / "home"),
                "XDG_CONFIG_HOME": str(root / "cfg"),
                "XDG_DATA_HOME": str(root / "data"),
                "XDG_STATE_HOME": str(root / "state"),
            }
            paths = resolve_app_paths(env)
            self.assertEqual(paths.config_dir, root / "cfg" / APP_NAME)
            self.assertEqual(paths.data_dir, root / "data" / APP_NAME)
            self.assertEqual(paths.state_dir, root / "state" / APP_NAME)
            self.assertEqual(paths.skills_store_root, root / "data" / APP_NAME / "skills")
            self.assertEqual(paths.mutation_audit_path, root / "state" / APP_NAME / "audit.log")
            self.assertEqual(paths.api_token_path, root / "state" / APP_NAME / "api-token")
            self.assertEqual(paths.marketplace_cache_root, root / "state" / APP_NAME / "marketplace")
            self.assertEqual(paths.agents_audit_path, root / "state" / APP_NAME / "agents-audit.json")
            self.assertEqual(paths.agents_conflicts_root, root / "state" / APP_NAME / "agents" / "conflicts")
            self.assertEqual(paths.slash_command_store_root, root / "data" / APP_NAME / "slash-commands")
            self.assertEqual(paths.settings_path, root / "data" / APP_NAME / "settings.json")

    def test_linux_xdg_config_home_does_not_change_default_settings_path(self) -> None:
        with isolated_env("linux"), TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / "home"
            data_home = root / "data"

            without_config_override = resolve_app_paths(
                {
                    "HOME": str(home),
                    "XDG_DATA_HOME": str(data_home),
                }
            )
            with_config_override = resolve_app_paths(
                {
                    "HOME": str(home),
                    "XDG_CONFIG_HOME": str(root / "config"),
                    "XDG_DATA_HOME": str(data_home),
                }
            )

            self.assertEqual(without_config_override.data_dir, data_home / APP_NAME)
            self.assertEqual(with_config_override.data_dir, data_home / APP_NAME)
            self.assertEqual(
                without_config_override.settings_path,
                data_home / APP_NAME / "settings.json",
            )
            self.assertEqual(
                with_config_override.settings_path,
                data_home / APP_NAME / "settings.json",
            )

    def test_settings_path_env_overrides_settings_path(self) -> None:
        with isolated_env("darwin"), TemporaryDirectory() as temp:
            new_custom = Path(temp) / "new" / "settings.json"
            legacy_custom = Path(temp) / "legacy" / "settings.json"

            # Case 1: new name alone -> honored
            paths_new = resolve_app_paths({
                "HOME": str(Path(temp) / "home"),
                SETTINGS_PATH_ENV: str(new_custom),
            })
            self.assertEqual(paths_new.settings_path, new_custom)

            # Case 2: legacy name alone -> honored
            paths_legacy = resolve_app_paths({
                "HOME": str(Path(temp) / "home"),
                legacy_name(SETTINGS_PATH_ENV): str(legacy_custom),
            })
            self.assertEqual(paths_legacy.settings_path, legacy_custom)

            # Case 3: both set -> new name wins
            paths_both = resolve_app_paths({
                "HOME": str(Path(temp) / "home"),
                SETTINGS_PATH_ENV: str(new_custom),
                legacy_name(SETTINGS_PATH_ENV): str(legacy_custom),
            })
            self.assertEqual(paths_both.settings_path, new_custom)

    def test_state_dir_env_isolates_config_data_and_state_together(self) -> None:
        """--state-dir / STATE_DIR_ENV is a full isolation root, not just the runtime-state
        subdirectory.

        This is the fix for the defect recorded in RECOMMENDATIONS.md #1.4: the README
        promises it "isolates a run... so CI or a throwaway sandbox never touches the real
        store," which was false when the override reached only ``state_dir``. Settings and
        every asset family's manifests live under ``config_dir``/``data_dir``, so isolation
        requires all three to collapse into the override, exactly as they already do by
        default on macOS when no XDG variable is set.
        """
        with isolated_env("darwin"), TemporaryDirectory() as temp:
            new_state = Path(temp) / "new_runtime"
            legacy_state = Path(temp) / "legacy_runtime"

            # Case 1: new name alone -> honored, and it is config_dir/data_dir/state_dir alike.
            paths_new = resolve_app_paths({
                "HOME": str(Path(temp) / "home"),
                STATE_DIR_ENV: str(new_state),
            })
            self.assertEqual(paths_new.config_dir, new_state)
            self.assertEqual(paths_new.data_dir, new_state)
            self.assertEqual(paths_new.state_dir, new_state)
            self.assertEqual(paths_new.runtime_state_path, new_state / "runtime.json")
            self.assertEqual(paths_new.settings_path, new_state / "settings.json")
            self.assertEqual(paths_new.skills_store_root, new_state / "skills")
            self.assertEqual(paths_new.mutation_audit_path, new_state / "audit.log")

            # Case 2: legacy name alone -> honored the same way.
            paths_legacy = resolve_app_paths({
                "HOME": str(Path(temp) / "home"),
                legacy_name(STATE_DIR_ENV): str(legacy_state),
            })
            self.assertEqual(paths_legacy.config_dir, legacy_state)
            self.assertEqual(paths_legacy.data_dir, legacy_state)
            self.assertEqual(paths_legacy.state_dir, legacy_state)
            self.assertEqual(paths_legacy.runtime_state_path, legacy_state / "runtime.json")

            # Case 3: both set -> new name wins, for all three dirs.
            paths_both = resolve_app_paths({
                "HOME": str(Path(temp) / "home"),
                STATE_DIR_ENV: str(new_state),
                legacy_name(STATE_DIR_ENV): str(legacy_state),
            })
            self.assertEqual(paths_both.config_dir, new_state)
            self.assertEqual(paths_both.data_dir, new_state)
            self.assertEqual(paths_both.state_dir, new_state)

    def test_state_dir_env_overrides_xdg_variables_too(self) -> None:
        # A full isolation root has to win over XDG variables, not just the platform
        # default -- otherwise setting both leaves data_dir/config_dir pointed at the
        # real XDG location while only state_dir is isolated, the exact bug being fixed.
        with isolated_env("linux"), TemporaryDirectory() as temp:
            root = Path(temp)
            isolated = root / "isolated"
            env = {
                "HOME": str(root / "home"),
                "XDG_CONFIG_HOME": str(root / "cfg"),
                "XDG_DATA_HOME": str(root / "data"),
                "XDG_STATE_HOME": str(root / "state"),
                STATE_DIR_ENV: str(isolated),
            }
            paths = resolve_app_paths(env)
            self.assertEqual(paths.config_dir, isolated)
            self.assertEqual(paths.data_dir, isolated)
            self.assertEqual(paths.state_dir, isolated)

    def test_linux_defaults_use_hidden_harnessam_store(self) -> None:
        with isolated_env("linux"), TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            paths = resolve_app_paths({"HOME": str(home)})
            self.assertEqual(paths.config_dir, home / ".harnessam")
            self.assertEqual(paths.data_dir, home / ".harnessam")
            self.assertEqual(paths.state_dir, home / ".harnessam")

    def test_linux_defaults_migrate_previous_xdg_data_store(self) -> None:
        with isolated_env("linux"), TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            previous = home / ".local" / "share" / APP_NAME
            previous.mkdir(parents=True)
            (previous / "skills").mkdir()
            paths = resolve_app_paths({"HOME": str(home)})
            new_store = home / ".harnessam"
            self.assertEqual(paths.data_dir, new_store)
            self.assertTrue((new_store / "skills").is_dir())
            self.assertTrue(previous.is_symlink())
            self.assertEqual(previous.resolve(), new_store.resolve())

    def test_linux_xdg_override_migrates_legacy_store_name(self) -> None:
        with isolated_env("linux"), TemporaryDirectory() as temp:
            root = Path(temp)
            legacy_data = root / "data" / LEGACY_APP_NAME
            legacy_data.mkdir(parents=True)
            (legacy_data / "skills").mkdir()

            paths = resolve_app_paths(
                {
                    "HOME": str(root / "home"),
                    "XDG_DATA_HOME": str(root / "data"),
                }
            )

            new_data = root / "data" / APP_NAME
            self.assertEqual(paths.data_dir, new_data)
            self.assertTrue((new_data / "skills").is_dir())
            self.assertTrue(legacy_data.is_symlink())
            self.assertEqual(legacy_data.resolve(), new_data.resolve())

    def test_unsupported_platform_fails_clearly(self) -> None:
        with isolated_env("win32"), TemporaryDirectory() as temp:
            with self.assertRaisesRegex(RuntimeError, "unsupported platform: win32"):
                resolve_app_paths({"HOME": str(Path(temp) / "home")})

    def test_store_config_file_redirects_portable_store_while_keeping_state_local(self) -> None:
        with isolated_env("linux"), TemporaryDirectory() as temp:
            home = Path(temp) / "home"
            custom = home / "hq" / "harness"
            default_store = home / ".harnessam"
            save_configured_store_dir(default_store / "store.json", custom, home=home)

            paths = resolve_app_paths({"HOME": str(home)})

            self.assertEqual(paths.store_source, "config")
            self.assertEqual(paths.default_data_dir, default_store)
            self.assertEqual(paths.data_dir, custom)
            self.assertEqual(paths.config_dir, default_store)
            self.assertEqual(paths.state_dir, default_store)
            self.assertEqual(paths.skills_store_root, custom / "skills")
            self.assertEqual(paths.agents_root, custom / "agents")
            self.assertEqual(paths.bindings_ledger_path, custom / "bindings.json")
            self.assertEqual(paths.settings_path, custom / "settings.json")
            # Device-local state remains in ~/.harnessam
            self.assertEqual(paths.store_config_path, default_store / "store.json")
            self.assertEqual(paths.api_token_path, default_store / "api-token")
            self.assertEqual(paths.marketplace_cache_root, default_store / "marketplace")
            self.assertEqual(paths.mutation_audit_path, default_store / "audit.log")
            self.assertEqual(paths.agents_audit_path, default_store / "agents-audit.json")
            self.assertEqual(paths.agents_conflicts_root, default_store / "agents" / "conflicts")
            self.assertEqual(paths.runtime_state_path, default_store / "runtime.json")
            self.assertEqual(paths.server_log_path, default_store / "server.log")

    def test_store_config_outside_home_and_corrupt_fallback(self) -> None:
        with isolated_env("darwin"), TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / "home"
            outside = root / "external-store"
            config_path = home / ".harnessam" / "store.json"
            save_configured_store_dir(config_path, outside, home=home)

            paths = resolve_app_paths({"HOME": str(home)})
            self.assertEqual(paths.store_source, "config")
            self.assertEqual(paths.data_dir, outside)

            # Corrupt store.json degrades safely to default store
            config_path.write_text("{corrupt", encoding="utf-8")
            fallback = resolve_app_paths({"HOME": str(home)})
            self.assertEqual(fallback.store_source, "default")
            self.assertEqual(fallback.data_dir, home / ".harnessam")

    def test_store_dir_precedence_and_no_legacy_migration(self) -> None:
        with isolated_env("linux"), TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / "home"
            xdg_data = root / "xdg-data"
            legacy_xdg = home / ".local" / "share" / APP_NAME
            legacy_xdg.mkdir(parents=True)
            config_store = home / "hq" / "harness"
            env_store = root / "env-store"
            state_dir = root / "isolated"
            save_configured_store_dir(
                root / "xdg-cfg" / APP_NAME / "store.json",
                config_store,
                home=home,
            )

            # XDG_DATA_HOME loses to store.json
            paths_cfg = resolve_app_paths(
                {
                    "HOME": str(home),
                    "XDG_CONFIG_HOME": str(root / "xdg-cfg"),
                    "XDG_DATA_HOME": str(xdg_data),
                    "XDG_STATE_HOME": str(root / "xdg-state"),
                }
            )
            self.assertEqual(paths_cfg.store_source, "config")
            self.assertEqual(paths_cfg.data_dir, config_store)

            # STORE_DIR_ENV beats store.json and XDG_DATA_HOME without migrating legacy store
            paths_env = resolve_app_paths(
                {
                    "HOME": str(home),
                    "XDG_CONFIG_HOME": str(root / "xdg-cfg"),
                    "XDG_DATA_HOME": str(xdg_data),
                    "XDG_STATE_HOME": str(root / "xdg-state"),
                    STORE_DIR_ENV: str(env_store),
                }
            )
            self.assertEqual(paths_env.store_source, "env")
            self.assertEqual(paths_env.data_dir, env_store)
            self.assertFalse(legacy_xdg.is_symlink())
            self.assertTrue(legacy_xdg.is_dir())

            # STATE_DIR_ENV beats everything including STORE_DIR_ENV and store.json
            paths_state = resolve_app_paths(
                {
                    "HOME": str(home),
                    "XDG_CONFIG_HOME": str(root / "xdg-cfg"),
                    "XDG_DATA_HOME": str(xdg_data),
                    "XDG_STATE_HOME": str(root / "xdg-state"),
                    STORE_DIR_ENV: str(env_store),
                    STATE_DIR_ENV: str(state_dir),
                }
            )
            self.assertEqual(paths_state.store_source, "state_dir")
            self.assertEqual(paths_state.data_dir, state_dir)
            self.assertEqual(paths_state.config_dir, state_dir)
            self.assertEqual(paths_state.state_dir, state_dir)


if __name__ == "__main__":
    unittest.main()
