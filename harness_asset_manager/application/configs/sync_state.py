from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from harness_asset_manager.atomic_files import atomic_write_text, file_lock


class ConfigSyncStateStore:
    """What this device last had in common with the manifest, per harness.

    Device-local on purpose: it is the merge base that says whether the manifest or
    the harness file moved. Losing it only loses that direction.
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> dict[str, Any]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def get(self, harness: str, *, manifest: Path) -> dict[str, Any] | None:
        """The base, unless it was recorded against a different store's manifest."""
        base = self._load().get(harness)
        if not isinstance(base, dict) or base.get("manifest") != str(manifest):
            return None
        if not all(isinstance(base.get(side), dict) for side in ("local", "record")):
            return None
        return base

    def set(self, harness: str, *, manifest: Path, local: Mapping[str, Any], record: Mapping[str, Any]) -> None:
        base = {"manifest": str(manifest), "local": dict(local), "record": dict(record)}
        if self.get(harness, manifest=manifest) != base:
            self._write(harness, base)

    def forget(self, harness: str) -> None:
        if harness in self._load():
            self._write(harness, None)

    def _write(self, harness: str, base: dict[str, Any] | None) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with file_lock(self.path.with_suffix(".lock")):
                payload = self._load()
                if base is None:
                    payload.pop(harness, None)
                else:
                    payload[harness] = base
                atomic_write_text(self.path, json.dumps(payload, indent=2) + "\n")
        except OSError:
            pass  # Best effort: the manifest or harness write already succeeded.
