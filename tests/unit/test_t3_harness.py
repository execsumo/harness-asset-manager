from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from harness_asset_manager.application.configs.service import ConfigsService
from harness_asset_manager.application.configs.store import ConfigStore
from harness_asset_manager.application.configs.sync_state import ConfigSyncStateStore
from harness_asset_manager.application.mcp.adapters import build_mcp_adapters
from harness_asset_manager.application.mcp.mappers import get_mapper
from harness_asset_manager.application.mcp.store import McpServerSpec, McpSource
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness import HarnessKernelService, HarnessSupportStore


class _NoTags:
    def get_tags(self, family, harness):
        return []


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


class _Device:
    """One machine: its own home and state, sharing a copied manifest."""

    def __init__(self, root: Path) -> None:
        self.home = root / "home"
        self.settings = self.home / ".t3" / "userdata" / "settings.json"
        self.keybindings = self.settings.with_name("keybindings.json")
        self.manifest = root / "store" / "configs" / "manifest.json"
        self.kernel = HarnessKernelService.from_environment(
            {"HOME": str(self.home), "PATH": "", "T3CODE_HOME": str(self.home / ".t3")},
            support_store=HarnessSupportStore(root / "settings.json"),
        )
        self.configs = ConfigsService(
            ConfigStore(self.manifest),
            self.kernel,
            _NoTags(),  # type: ignore[arg-type]
            ConfigSyncStateStore(root / "state" / "configs-sync.json"),
        )

    def read(self) -> dict:
        return json.loads(self.settings.read_text(encoding="utf-8"))

    def pull(self, other: "_Device") -> None:
        self.manifest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(other.manifest, self.manifest)

    def row(self) -> dict:
        return self.configs.list()["t3"]


class T3ConfigSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a = _Device(Path(tmp.name) / "a")
        self.b = _Device(Path(tmp.name) / "b")

    def _share(self) -> None:
        """Device A manages T3; device B pulls and applies it."""
        _write(self.a.settings, {"defaultAutoPull": True, "threadGroupsEnabled": True, "environmentName": "a"})
        _write(self.a.keybindings, [{"key": "mod+j", "command": "terminal.toggle"}])
        _write(self.b.settings, {"environmentName": "b"})
        self.a.configs.enable("t3")
        self.b.pull(self.a)
        self.b.configs.restore("t3")

    def test_installed_without_a_cli_on_path(self) -> None:
        status = {s.harness: s for s in self.a.kernel.harness_statuses()}
        self.assertFalse(status["t3"].installed)
        _write(self.a.settings, {})
        status = {s.harness: s for s in self.a.kernel.harness_statuses()}
        self.assertTrue(status["t3"].installed)

    def test_capture_leaves_device_keys_behind_and_carries_keybindings(self) -> None:
        _write(
            self.a.settings,
            {
                "defaultAutoPull": True,
                "environmentName": "a",
                "projectSettingsOverrides": {"id": {}},
                "mcpServers": {},
                "providerInstances": {"codex": {"config": {"binaryPath": "/opt/codex"}}},
            },
        )
        _write(self.a.keybindings, [{"key": "mod+j", "command": "terminal.toggle"}])
        self.a.configs.enable("t3")
        row = self.a.row()
        self.assertEqual(sorted(row["preferences"]), ["defaultAutoPull", "keybindings.json"])
        self.assertEqual(row["withheld"], ["providerInstances"])
        self.assertEqual(row["driftState"], "—")

    def test_new_device_receives_settings_and_keeps_its_own_identity(self) -> None:
        self._share()
        self.assertEqual(self.b.read(), {"environmentName": "b", "defaultAutoPull": True, "threadGroupsEnabled": True})
        self.assertEqual(json.loads(self.b.keybindings.read_text())[0]["key"], "mod+j")
        self.assertEqual(self.b.row()["driftState"], "—")

    def test_direction_says_which_side_moved(self) -> None:
        self._share()
        self.assertIsNone(self.b.row()["direction"])
        _write(self.a.settings, {**self.a.read(), "defaultAutoPull": False})
        self.assertEqual(self.a.row()["direction"], "outgoing")
        self.a.configs.capture(explicit=True, harness="t3")
        self.b.pull(self.a)
        self.assertEqual(self.b.row()["direction"], "incoming")
        _write(self.b.settings, {**self.b.read(), "threadGroupsEnabled": False})
        self.assertEqual(self.b.row()["direction"], "both")

    def test_bulk_capture_does_not_revert_an_unapplied_change(self) -> None:
        self._share()
        _write(self.a.settings, {**self.a.read(), "defaultAutoPull": False})
        self.a.configs.capture(explicit=True, harness="t3")
        self.b.pull(self.a)
        self.b.configs.capture(explicit=True)
        self.assertFalse(self.b.row()["preferences"]["defaultAutoPull"])
        self.b.configs.capture(explicit=True, harness="t3")
        self.assertTrue(self.b.row()["preferences"]["defaultAutoPull"])

    def test_a_reset_to_default_propagates(self) -> None:
        # T3 drops a preference from the file when it returns to its default.
        self._share()
        settings = self.a.read()
        del settings["threadGroupsEnabled"]
        _write(self.a.settings, settings)
        self.a.configs.capture(explicit=True, harness="t3")
        self.b.pull(self.a)
        self.b.configs.restore("t3")
        self.assertNotIn("threadGroupsEnabled", self.b.read())
        self.assertEqual(self.b.row()["driftState"], "—")

    def test_restoring_again_keeps_what_only_this_device_has(self) -> None:
        self._share()
        _write(self.b.settings, {**self.b.read(), "workflowsEnabled": True})
        self.b.configs.restore("t3")
        self.assertEqual(self.b.row()["direction"], "outgoing")
        self.b.configs.restore("t3")
        self.assertIs(self.b.read()["workflowsEnabled"], True)

    def test_bulk_capture_leaves_a_device_that_never_synced_alone(self) -> None:
        self._share()
        shutil.rmtree(self.b.home.parent / "state")
        _write(self.b.settings, {**self.b.read(), "defaultAutoPull": False})
        self.assertEqual(self.b.row()["direction"], "unknown")
        self.b.configs.capture(explicit=True)
        self.assertTrue(self.b.row()["preferences"]["defaultAutoPull"])

    def test_secret_variables_never_reach_the_manifest_or_get_replaced(self) -> None:
        self._share()
        for variable in (
            {"name": "ANTHROPIC_AUTH_TOKEN", "value": "plain-value", "sensitive": False},
            {"name": "X", "value": "", "sensitive": True, "valueRedacted": True},
        ):
            local = {"claude": {"environment": [variable]}}
            _write(self.a.settings, {**self.a.read(), "providerInstances": local})
            self.a.configs.capture(explicit=True, harness="t3")
            self.assertNotIn("providerInstances", self.a.row()["preferences"])
            self.assertNotIn("plain-value", self.a.manifest.read_text())

    def test_capture_keeps_the_shared_value_for_a_key_this_device_cannot_carry(self) -> None:
        _write(self.a.settings, {"providerInstances": {"codex": {"enabled": False}}})
        self.a.configs.enable("t3")
        local = {"codex": {"config": {"binaryPath": "/opt/codex"}}}
        _write(self.b.settings, {"providerInstances": local, "defaultAutoPull": True})
        self.b.pull(self.a)
        self.b.configs.restore("t3")
        self.b.configs.capture(explicit=True, harness="t3")
        self.assertEqual(self.b.row()["preferences"]["providerInstances"], {"codex": {"enabled": False}})
        self.assertEqual(self.b.row()["driftState"], "—")

    def test_removing_keybindings_propagates(self) -> None:
        self._share()
        self.a.keybindings.unlink()
        self.a.configs.capture(explicit=True, harness="t3")
        self.b.pull(self.a)
        self.b.configs.restore("t3")
        self.assertFalse(self.b.keybindings.exists())
        self.assertEqual(self.b.row()["driftState"], "—")

    def test_restoring_a_conflict_takes_the_shared_removal(self) -> None:
        self._share()
        _write(self.a.settings, {"defaultAutoPull": True, "environmentName": "a"})
        self.a.configs.capture(explicit=True, harness="t3")
        _write(self.b.settings, {**self.b.read(), "threadGroupsEnabled": False})
        self.b.pull(self.a)
        self.assertEqual(self.b.row()["direction"], "both")
        self.assertEqual(self.b.configs.capture(explicit=True), ["t3"])
        self.b.configs.restore("t3")
        self.assertNotIn("threadGroupsEnabled", self.b.read())
        self.assertEqual(self.b.row()["driftState"], "—")

    def test_credential_shaped_values_stay_on_the_device(self) -> None:
        for value in (
            {"claude": {"environment": [{"name": "ANTHROPIC_KEY", "value": "v", "sensitive": False}]}},
            {"claude": {"env": {"GITHUB_PAT": "v"}}},
            {"claude": {"model": "sk-ant-api03-" + "a" * 30}},
            {"claude": {"launchArgs": "--verbose --password=hunter2"}},
        ):
            _write(self.a.settings, {"providerInstances": value, "keybindingPreset": "x"})
            self.a.configs.enable("t3")
            self.assertNotIn("providerInstances", self.a.row()["preferences"], value)

    def test_an_unreadable_keybindings_file_is_left_alone(self) -> None:
        self._share()
        self.b.keybindings.write_text("[,]", encoding="utf-8")
        self.b.configs.restore("t3")
        self.assertEqual(self.b.keybindings.read_text(), "[,]")
        self.b.configs.capture(explicit=True, harness="t3")
        self.assertIn("keybindings.json", self.b.row()["preferences"])

    def test_a_merge_base_from_another_store_deletes_nothing(self) -> None:
        self._share()
        self.b.manifest.write_text(
            json.dumps({"configs": {"t3": {"preferences": {"defaultAutoPull": True}}}}), encoding="utf-8"
        )
        self.b.configs.store = ConfigStore(self.b.manifest.rename(self.b.manifest.with_name("other.json")))
        self.b.configs.restore("t3")
        self.assertIs(self.b.read()["threadGroupsEnabled"], True)

    def test_a_key_that_became_unportable_is_not_read_as_removed(self) -> None:
        self._share()
        _write(self.a.settings, {**self.a.read(), "threadGroupsEnabled": "/opt/somewhere"})
        self.a.configs.capture(explicit=True, harness="t3")
        self.b.pull(self.a)
        self.b.configs.restore("t3")
        self.assertIs(self.b.read()["threadGroupsEnabled"], True)

    def test_restore_keeps_a_local_value_that_could_not_travel(self) -> None:
        self._share()
        local = {"codex": {"config": {"binaryPath": "/opt/codex"}}}
        _write(self.a.settings, {**self.a.read(), "providerInstances": {"codex": {"enabled": False}}})
        self.a.configs.capture(explicit=True, harness="t3")
        _write(self.b.settings, {**self.b.read(), "providerInstances": local})
        self.b.pull(self.a)
        self.b.configs.restore("t3")
        self.assertEqual(self.b.read()["providerInstances"], local)

    def test_unchanged_capture_does_not_rewrite_the_manifest(self) -> None:
        self._share()
        before = self.a.manifest.read_bytes()
        self.a.configs.capture(explicit=True)
        self.assertEqual(self.a.manifest.read_bytes(), before)


def _spec(name: str = "docs", **fields) -> McpServerSpec:
    fields.setdefault("transport", "stdio")
    if fields["transport"] == "stdio":
        fields.setdefault("command", "npx")
    return McpServerSpec(name=name, display_name=name, source=McpSource.manual(name), **fields)


_SECRET_ENTRY = {
    "enabled": True,
    "transport": {
        "type": "stdio",
        "command": "npx",
        "env": [{"name": "TOKEN", "value": "", "sensitive": True, "valueRedacted": True}],
    },
}


class T3McpTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.device = _Device(Path(tmp.name))
        self.adapter = next(a for a in build_mcp_adapters(self.device.kernel) if a.harness == "t3")

    def test_written_entry_uses_t3_shape_and_scans_as_managed(self) -> None:
        _write(self.device.settings, {"defaultAutoPull": True})
        spec = _spec(args=("-y", "docs"), env=(("LEVEL", "info"),))
        self.adapter.enable_server(spec)
        self.assertEqual(
            self.device.read()["mcpServers"]["docs"],
            {
                "enabled": True,
                "transport": {
                    "type": "stdio",
                    "command": "npx",
                    "args": ["-y", "docs"],
                    "env": [{"name": "LEVEL", "value": "info", "sensitive": False}],
                },
            },
        )
        self.assertTrue(self.device.read()["defaultAutoPull"])
        self.assertEqual([e.state for e in self.adapter.scan((spec,)).entries], ["managed"])

    def test_adoption_round_trips_http_entry(self) -> None:
        mapper = get_mapper("t3")
        entry = {"enabled": False, "transport": {"type": "http", "url": "http://host/mcp", "headers": []}}
        self.assertEqual(mapper.spec_to_dict(mapper.dict_to_spec("kanzo", entry)), entry)

    def test_refuses_entries_that_would_make_t3_discard_its_settings(self) -> None:
        mapper = get_mapper("t3")
        for spec in (_spec("My Server"), _spec("t3-code"), _spec("x" * 49), _spec(command="")):
            with self.assertRaises(MutationError):
                mapper.spec_to_dict(spec)

    def test_the_default_flag_does_not_make_a_server_look_different(self) -> None:
        mapper = get_mapper("t3")
        entry = {"enabled": True, "transport": {"type": "http", "url": "http://host/mcp", "headers": []}}
        self.assertEqual(mapper.dict_to_spec("kanzo", entry).extras, ())
        spec = _spec(extras=(("startup_timeout_sec", 5), ("enabled", False)))
        written = mapper.spec_to_dict(spec)
        self.assertEqual(sorted(written), ["enabled", "transport"])
        self.assertIs(written["enabled"], False)

    def test_a_server_t3_cannot_express_is_reported_not_raised(self) -> None:
        _write(self.device.settings, {"mcpServers": {"docs": _SECRET_ENTRY}})
        scan = self.adapter.scan((_spec(transport="sse", url="http://host/sse"),))
        self.assertEqual([e.state for e in scan.entries], ["drifted"])

    def test_a_server_t3_never_had_does_not_block_archiving(self) -> None:
        _write(self.device.settings, {"mcpServers": {}})
        self.adapter.verify_archive_binding(_spec(name="GitHub"))

    def test_never_replaces_or_removes_an_oauth_entry(self) -> None:
        entry = {"transport": {"type": "http", "url": "http://h", "oauth": {"clientId": "c"}}}
        _write(self.device.settings, {"mcpServers": {"docs": entry}})
        with self.assertRaises(MutationError):
            self.adapter.enable_server(_spec())
        with self.assertRaises(MutationError):
            self.adapter.disable_server("docs")

    def test_never_removes_secrets_t3_holds(self) -> None:
        _write(self.device.settings, {"mcpServers": {"docs": _SECRET_ENTRY}})
        with self.assertRaises(MutationError):
            self.adapter.disable_server("docs")
        self.assertIn("docs", self.device.read()["mcpServers"])

    def test_never_overwrites_secrets_t3_holds(self) -> None:
        _write(self.device.settings, {"mcpServers": {"docs": _SECRET_ENTRY}})
        with self.assertRaises(MutationError):
            get_mapper("t3").dict_to_spec("docs", _SECRET_ENTRY)
        before = self.device.settings.read_bytes()
        with self.assertRaises(MutationError):
            self.adapter.enable_server(_spec())
        self.assertEqual(self.device.settings.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
