from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from harness_asset_manager.application.asset_tags import AssetTagService
from harness_asset_manager.atomic_files import atomic_write_text, file_lock
from harness_asset_manager.config_document import (
    ConfigDocumentError,
    dump_config_document,
    load_config_document,
)
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness import (
    ConfigSubtreeBindingProfile,
    HarnessKernelService,
)
from harness_asset_manager.portable_paths import to_portable_path

from .extraction import extract_preferences
from .model import ConfigRecord
from .store import ConfigStore
from .sync_state import ConfigSyncStateStore


class ConfigsService:
    def __init__(
        self,
        store: ConfigStore,
        kernel: HarnessKernelService,
        asset_tag_service: AssetTagService,
        sync_state: ConfigSyncStateStore,
    ) -> None:
        self.store = store
        self.sync_state = sync_state
        self.kernel = kernel
        self.asset_tag_service = asset_tag_service

    def _hash_prefs(self, prefs: dict[str, Any]) -> str:
        return hashlib.sha256(
            json.dumps(prefs, sort_keys=True).encode("utf-8")
        ).hexdigest()

    def _get_binding_profile(
        self, harness_name: str
    ) -> ConfigSubtreeBindingProfile | None:
        bindings = self.kernel.bindings_for_family("configs")
        for binding in bindings:
            if binding.definition.harness == harness_name:
                if isinstance(binding.profile, ConfigSubtreeBindingProfile):
                    return binding.profile
        return None

    def _local_state(self, harness_name: str) -> tuple[dict[str, Any], frozenset[str]]:
        """The portable preferences on this device, and the keys that cannot travel."""
        profile = self._get_binding_profile(harness_name)
        if not profile:
            return {}, frozenset()
        doc = _read(profile.resolve_config_path(self.kernel.context), profile.file_format, harness_name)
        unreadable: set[str] = set()
        for key, resolver in profile.companion_documents:
            path = resolver(self.kernel.context)
            if not path.is_file():
                continue
            try:
                doc[key] = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                unreadable.add(key)
        preferences = extract_preferences(doc, profile.exclusion_keys, str(self.kernel.context.home))
        unportable = {str(k) for k in doc if k not in preferences and k not in profile.exclusion_keys}
        return preferences, frozenset(unportable | unreadable)

    def _extract_local(self, harness_name: str) -> dict[str, Any]:
        return self._local_state(harness_name)[0]

    def _stored(self, harness: str, record: ConfigRecord) -> dict[str, Any]:
        """The record's preferences, re-filtered by this version's portability rules."""
        profile = self._get_binding_profile(harness)
        if not profile:
            return dict(record.preferences)
        return extract_preferences(record.preferences, profile.exclusion_keys, str(self.kernel.context.home))

    def _compare(
        self, harness: str, record: ConfigRecord
    ) -> tuple[dict[str, Any], dict[str, Any], frozenset[str]]:
        """This device and the record, less the keys this device cannot exchange."""
        local, unportable = self._local_state(harness)
        stored = {k: v for k, v in record.preferences.items() if k not in unportable}
        return local, stored, unportable

    def _record(self, harness: str, config_path: Path) -> None:
        """Snapshot this device into the manifest and remember it as the merge base."""
        # The same lock restore holds, so a half-restored config is never published.
        with file_lock(config_path.with_suffix(config_path.suffix + ".lock")):
            self._record_locked(harness, config_path)

    def _record_locked(self, harness: str, config_path: Path) -> None:
        local, unportable = self._local_state(harness)
        existing = self.store.load().configs.get(harness)
        preferences = dict(local)
        if existing is not None:
            # This device cannot speak for a key it cannot carry, so keep what is there.
            safe = self._stored(harness, existing)
            preferences.update({k: safe[k] for k in unportable if k in safe})
        # An unchanged capture writes nothing, so synced stores do not churn on timestamps.
        if existing is None or existing.preferences != preferences:
            self.store.write_config(
                harness,
                ConfigRecord(
                    sourceFile=to_portable_path(config_path, home=self._portable_home()),
                    preferences=preferences,
                    capturedAt=datetime.now(timezone.utc).isoformat(),
                    revision=self._hash_prefs(preferences),
                ),
            )
        self.sync_state.set(harness, manifest=self.store.path, local=local, record=preferences)

    def _direction(self, harness: str, local: dict[str, Any], record: ConfigRecord) -> str | None:
        """Which side moved since this device last synced with the manifest."""
        _, unportable = self._local_state(harness)
        stored = {k: v for k, v in record.preferences.items() if k not in unportable}
        if local == stored:
            return None
        base = self.sync_state.get(harness, manifest=self.store.path)
        if base is None:
            return "unknown"
        local_moved = local != {k: v for k, v in base["local"].items() if k not in unportable}
        store_moved = stored != {k: v for k, v in base["record"].items() if k not in unportable}
        if store_moved:
            return "both" if local_moved else "incoming"
        # Unmoved since the last sync yet different: this device holds the extra.
        return "outgoing"

    def _portable_home(self) -> Path | None:
        home = getattr(getattr(self.kernel, "context", None), "home", None)
        return home if isinstance(home, Path) else None

    def capture(self, explicit: bool = False, harness: str | None = None) -> list[str]:
        """Capture local preferences to the manifest, for one harness or every managed one.

        Returns the drifted harnesses a bulk explicit capture deliberately left alone.
        """
        skipped: list[str] = []
        if harness is not None and self._get_binding_profile(harness) is None:
            raise MutationError(
                f"{harness} is not a harness with a config binding.",
                status=404,
                code="unknown_harness",
            )
        manifest = self.store.load()
        for binding in self.kernel.bindings_for_family("configs"):
            name = binding.definition.harness
            if harness is not None and name != harness:
                continue
            record = manifest.configs.get(name)
            config_path = binding.profile.resolve_config_path(self.kernel.context)
            if not record or not config_path.is_file():
                continue

            local, stored, _ = self._compare(name, record)
            if local != stored:
                if not explicit:
                    continue
                # A bulk capture only publishes changes known to be this device's own,
                # so it cannot revert another device's. Naming the harness can.
                if harness is None and self._direction(name, local, record) != "outgoing":
                    skipped.append(name)
                    continue
            elif harness is None and record.preferences != local:
                continue
            self._record(name, config_path)
        return skipped

    def enable(self, harness: str) -> None:
        """Enable managing a harness's config by capturing it."""
        binding = self._get_binding_profile(harness)
        if not binding:
            raise MutationError(
                f"{harness} is not a harness with a config binding.",
                status=404,
                code="unknown_harness",
            )

        config_path = binding.resolve_config_path(self.kernel.context)
        if not config_path.is_file():
            raise MutationError(
                f"{harness} has no config file to manage.",
                status=409,
                code="missing_config_file",
            )
        self._record(harness, config_path)

    def disable(self, harness: str) -> None:
        """Disable managing a harness's config by removing it from the manifest."""
        if not self._get_binding_profile(harness):
            raise MutationError(
                f"{harness} is not a harness with a config binding.",
                status=404,
                code="unknown_harness",
            )
        self.store.remove_config(harness)
        self.sync_state.forget(harness)

    def restore(self, harness: str) -> None:
        """Restore preferences from manifest to the local file."""
        profile = self._get_binding_profile(harness)
        if not profile:
            raise MutationError(
                f"{harness} is not a harness with a managed config.",
                status=404,
                code="unknown_harness",
            )

        manifest = self.store.load()
        record = manifest.configs.get(harness)
        if not record:
            raise MutationError(
                f"{harness} has no captured preferences to restore.",
                status=404,
                code="not_captured",
            )

        path = profile.resolve_config_path(self.kernel.context)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(path.suffix + ".lock")
        with file_lock(lock_path):
            doc = _read(path, profile.file_format, harness)
            local, unportable = self._local_state(harness)
            preferences = self._stored(harness, record)
            companions = {key: resolver(self.kernel.context) for key, resolver in profile.companion_documents}
            for key, value in preferences.items():
                # A local value holding paths or secrets was never ours to replace.
                if key in unportable:
                    continue
                if key not in companions:
                    doc[key] = value
                elif local.get(key) != value:
                    atomic_write_text(
                        companions[key], json.dumps(value, indent=2) + "\n", follow_symlinks=True
                    )
            # Drop what another device removed: a key this device and the manifest
            # agreed on at the last sync and the manifest no longer has. This is how a
            # preference reset to its default propagates. Restoring takes the shared
            # side, so a local edit to such a key goes too; unsynced keys stay.
            base = self.sync_state.get(harness, manifest=self.store.path)
            if base is not None:
                for key, synced in base["local"].items():
                    if base["record"].get(key) != synced or key in record.preferences:
                        continue
                    if key in unportable or key in profile.exclusion_keys:
                        continue
                    if key in companions:
                        companions[key].unlink(missing_ok=True)
                    else:
                        doc.pop(key, None)
            atomic_write_text(
                path,
                dump_config_document(doc, file_format=profile.file_format),
                follow_symlinks=True,
            )
            self.sync_state.set(
                harness,
                manifest=self.store.path,
                local=self._extract_local(harness),
                record=record.preferences,
            )

    def list(self) -> dict[str, Any]:
        manifest = self.store.load()
        result = {}
        for binding in self.kernel.bindings_for_family("configs"):
            harness = binding.definition.harness
            record = manifest.configs.get(harness)
            local_prefs = self._extract_local(harness)
            config_path = binding.profile.resolve_config_path(self.kernel.context)
            
            if not record or not config_path.is_file():
                result[harness] = {
                    "managed": False,
                    "hasRecord": record is not None,
                    "keyCount": 0,
                    "driftState": "—",
                    "direction": None,
                    "withheld": [],
                    "sourceFile": str(config_path),
                    "capturedAt": None,
                    "preferences": {},
                    "tags": self.asset_tag_service.get_tags("configs", harness)
                }
            else:
                key_count = len(record.preferences)
                local, stored, unportable = self._compare(harness, record)
                if local == stored:
                    drift_state = "—"
                    self.sync_state.set(
                        harness, manifest=self.store.path, local=local_prefs, record=record.preferences
                    )
                else:
                    drift_state = "drifted"

                result[harness] = {
                    "managed": True,
                    "hasRecord": True,
                    "keyCount": key_count,
                    "driftState": drift_state,
                    "direction": self._direction(harness, local_prefs, record),
                    "withheld": sorted(unportable),
                    "sourceFile": str(config_path),
                    "capturedAt": record.capturedAt,
                    "preferences": record.preferences,
                    "tags": self.asset_tag_service.get_tags("configs", harness)
                }
        return result

    def diff(self, harness: str) -> dict[str, Any]:
        profile = self._get_binding_profile(harness)
        if profile is None:
            raise MutationError(
                f"{harness} is not a harness with a managed config.",
                status=404,
                code="unknown_harness",
            )

        manifest = self.store.load()
        record = manifest.configs.get(harness)
        local_prefs = self._extract_local(harness)
        config_path = profile.resolve_config_path(self.kernel.context)

        if not record or not config_path.is_file():
            return {"state": "unmanaged", "missing": [], "extra": [], "changed": []}

        _, stored, _ = self._compare(harness, record)
        if local_prefs == stored:
            return {"state": "managed", "missing": [], "extra": [], "changed": []}

        missing = sorted(set(stored) - set(local_prefs))
        extra = sorted(set(local_prefs) - set(stored))
        changed = sorted(
            k
            for k in set(stored) & set(local_prefs)
            if stored[k] != local_prefs[k]
        )

        return {
            "state": "drifted",
            "direction": self._direction(harness, local_prefs, record),
            "missing": missing,
            "extra": extra,
            "changed": changed,
        }

def _read(path: Path, file_format: str, harness: str) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        return load_config_document(path.read_text(encoding="utf-8"), file_format=file_format)
    except ConfigDocumentError as error:
        raise MutationError(f"{harness} config file is {error}", status=409) from error
