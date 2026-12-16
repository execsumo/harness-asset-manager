from __future__ import annotations

import threading
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from harness_asset_manager.application.auto_adopt import record_auto_adopt
from harness_asset_manager.application.mutation_audit import MutationAuditJournal
from harness_asset_manager.atomic_files import file_lock
from harness_asset_manager.portable_paths import is_sync_artifact

from .inventory import InventoryEntry, SkillInventory
from .mutations import SkillsMutationService
from .policy import read_only_sighting
from .read_models import SkillsReadModelService


@dataclass(frozen=True)
class SkillsAutoAdoptOutcome:
    adopted: tuple[str, ...] = ()
    skipped: tuple[tuple[str, str], ...] = ()


class SkillsAutoAdoptService:
    """Adopt new, unmanaged skill directories when their ownership is unambiguous.

    Skills are directory symlinks, so an existing managed binding cannot be
    clobbered by the harness. The only automatic case here is a genuinely new
    local directory. All copies of the same skill must have the same fingerprint;
    differing local copies remain for manual review.
    """

    def __init__(
        self,
        *,
        read_models: SkillsReadModelService,
        mutations: SkillsMutationService,
        is_enabled: Callable[[], bool],
        journal: MutationAuditJournal,
        lock_path: Path,
        default_harnesses: Callable[[], tuple[str, ...]] | None = None,
    ) -> None:
        self.read_models = read_models
        self.mutations = mutations
        self.is_enabled = is_enabled
        self.journal = journal
        self.lock_path = lock_path
        self.default_harnesses = default_harnesses or (lambda: ())
        # Per-thread reentrancy guard; see SkillsQueryService for why this must not be
        # a plain instance flag. Cross-thread callers fall through to file_lock, which
        # serializes them and leaves each one reading freshly reconciled state.
        self._reconcile_state = threading.local()

    def reconcile(self) -> SkillsAutoAdoptOutcome:
        if not self.is_enabled() or getattr(self._reconcile_state, "active", False):
            return SkillsAutoAdoptOutcome()

        self._reconcile_state.active = True
        try:
            with file_lock(self.lock_path):
                snapshot = self.read_models.snapshot()
                inventory = SkillInventory.from_snapshot(
                    store_scan=snapshot.store_scan,
                    harness_scans=self.read_models.visible_scans(snapshot),
                )
                unmanaged = [entry for entry in inventory.entries if entry.kind == "unmanaged"]
                grouped: dict[tuple[str, str, str], list[InventoryEntry]] = defaultdict(list)
                for entry in unmanaged:
                    grouped[(entry.name, entry.source.kind, entry.source.locator)].append(entry)

                adopted: list[str] = []
                skipped: list[tuple[str, str]] = []
                for entries in grouped.values():
                    revisions = {entry.current_revision for entry in entries}
                    if len(revisions) != 1:
                        for entry in entries:
                            skipped.append((entry.skill_ref, "different local revisions require review"))
                        continue
                    entry = entries[0]
                    reason = self._unsafe_reason(entry)
                    if reason is not None:
                        skipped.append((entry.skill_ref, reason))
                        continue
                    try:
                        package_path = self.mutations.manage_entry(entry)
                        enabled = {
                            adapter.harness for adapter in self.read_models.enabled_installed_adapters()
                        }
                        # fx can already load this skill from another harness's root.
                        # Do not create an ambiguous second $name during automatic adoption.
                        if any(s.harness == "fx" and read_only_sighting(s.harness, s.scope) for s in entry.sightings):
                            enabled.discard("fx")
                        for harness in self.default_harnesses():
                            if harness in enabled:
                                self.mutations.enable_managed_package(package_path, harness)
                    except Exception as error:  # noqa: BLE001 — keep one bad skill from blocking the inventory
                        skipped.append((entry.skill_ref, str(error)))
                        record_auto_adopt(
                            self.journal,
                            family="skills",
                            ref=entry.skill_ref,
                            target_paths=self._paths(entry),
                            outcome="failed",
                            error_type=error.__class__.__name__,
                        )
                        continue
                    adopted.append(entry.skill_ref)
                    record_auto_adopt(
                        self.journal,
                        family="skills",
                        ref=entry.skill_ref,
                        target_paths=self._paths(entry),
                    )

                if adopted:
                    self.read_models.invalidate()
                return SkillsAutoAdoptOutcome(tuple(adopted), tuple(skipped))
        finally:
            self._reconcile_state.active = False

    @staticmethod
    def _unsafe_reason(entry: InventoryEntry) -> str | None:
        sightings = [
            sighting for sighting in entry.sightings
            if sighting.kind == "harness"
            and not (sighting.harness == "fx" and read_only_sighting(sighting.harness, sighting.scope))
        ]
        if not sightings:
            return "no harness copy was found"
        for sighting in sightings:
            if sighting.scope == "plugin":
                return "plugin skills require explicit adoption"
            if sighting.path is None:
                return "harness path is unavailable"
            if is_sync_artifact(sighting.path.name):
                return "sync or conflict artifact is not auto-adopted"
            if sighting.path.is_symlink():
                return "a symlink is not auto-adopted"
            if not sighting.path.is_dir():
                return "harness path is not a directory"
        return None

    @staticmethod
    def _paths(entry: InventoryEntry) -> tuple[str, ...]:
        return tuple(
            str(sighting.path)
            for sighting in entry.sightings
            if sighting.path is not None
        )


__all__ = ["SkillsAutoAdoptOutcome", "SkillsAutoAdoptService"]
