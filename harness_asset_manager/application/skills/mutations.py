from __future__ import annotations

import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Iterable

from harness_asset_manager.atomic_files import atomic_write_text, file_lock
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.binding_targets import BindingTarget

from .conformance import DESCRIPTION_MAX_LENGTH, slugify_skill_name
from .contracts import SkillsHarnessAdapter
from .document_utils import read_skill_document_and_metadata, render_skill_document
from .identity import SourceDescriptor
from .inventory import InventoryEntry, SkillInventory
from .manifest import load_skill_store_manifest
from .package import parse_skill_package
from .policy import (
    can_delete,
    can_manage,
    can_stop_managing,
    can_update,
    display_status,
    has_local_changes,
    read_only_sighting,
)
from .queries import SkillsQueryService
from .read_models import SkillsReadModelService
from .source_fetch import SourceFetchService

if TYPE_CHECKING:
    from harness_asset_manager.application.asset_tags import AssetTagService

logger = logging.getLogger(__name__)


class SkillsMutationService:
    def __init__(
        self,
        read_models: SkillsReadModelService,
        queries: SkillsQueryService,
        source_fetcher: SourceFetchService,
        asset_tags: AssetTagService | None = None,
    ) -> None:
        self.read_models = read_models
        self.queries = queries
        self.source_fetcher = source_fetcher
        self.asset_tags = asset_tags

    def _record_binding(
        self, package_dir: str | None, target: BindingTarget | str, *, bound: bool
    ) -> None:
        """Persist binding intent alongside the binding we just made on disk.

        Swallows failures on purpose. The adapter call has already succeeded by the
        time we get here, so the user's skill *is* enabled; a manifest that could not
        be written costs them a re-enable on their next device, which is strictly
        better than reporting a completed enable as a 500.
        """
        if not package_dir:
            return
        try:
            binding_target = (
                target
                if isinstance(target, BindingTarget)
                else BindingTarget.parse(target)
            )
            self.read_models.store.record_binding(
                package_dir,
                str(binding_target),
                bound=bound,
            )
        except OSError:
            return

    def set_skill_tags(self, skill_ref: str, tags: Iterable[str]) -> dict[str, object]:
        entry = self.queries.require_entry(skill_ref)
        if self.asset_tags is None:
            raise MutationError("asset tag service is not configured", status=500)
        updated_tags = self.asset_tags.set_tags("skills", entry.skill_ref, tags)
        self.read_models.invalidate()
        return {"tags": updated_tags}

    def set_archived(self, skill_ref: str, *, archived: bool) -> dict[str, bool]:
        entry = self.queries.require_entry(skill_ref)
        archive = self.queries.archive
        if archive is None:
            raise MutationError("archive store is not configured", status=500)
        if entry.kind != "managed" or not entry.package_dir or not entry.package_path:
            raise MutationError("only managed skills can be archived", status=400)
        if not archived and not archive.is_archived("skills", entry.skill_ref):
            return {"ok": True}
        if archived:
            # Include recorded scoped targets even when their harness is hidden.
            manifest = load_skill_store_manifest(self.read_models.store.manifest_path)
            recorded = next((e.enabled_harnesses for e in manifest.entries if e.package_dir == entry.package_dir), ())
            snapshot = self.read_models.snapshot()
            full_inventory = SkillInventory.from_snapshot(
                store_scan=snapshot.store_scan, harness_scans=snapshot.harness_scans
            )
            full_entry = full_inventory.find(entry.skill_ref) or entry
            enabled, disabled = self._partition_bound_adapters(full_entry)
            bindings = {target: (adapter, scope) for target, adapter, scope in enabled + disabled}
            for target in recorded:
                parsed = BindingTarget.parse(target)
                adapter = self.read_models.find_adapter(target)
                if adapter is None:
                    raise MutationError(f"cannot remove unknown binding: {target}", status=409)
                if adapter.has_binding(entry.package_dir, scope=parsed.scope, include_discovery=False):
                    bindings[target] = (adapter, parsed.scope)
            for target, (adapter, scope) in bindings.items():
                if not adapter.owns_binding(entry.package_path, scope=scope):
                    raise MutationError(f"cannot safely remove unverified binding: {target}", status=409)
            for adapter, scope in bindings.values():
                adapter.prepare_remove(entry.package_dir, scope=scope, package_path=entry.package_path)
            for target, (adapter, scope) in bindings.items():
                while adapter.has_binding(entry.package_dir, scope=scope, include_discovery=False):
                    path = adapter.binding_path(entry.package_dir, scope=scope)
                    if not adapter.owns_binding(entry.package_path, scope=scope):
                        raise MutationError(f"cannot safely remove unverified binding: {target}", status=409)
                    adapter.remove_binding(entry.package_dir, scope=scope, package_path=entry.package_path)
                    if path.is_symlink():
                        raise MutationError(f"unable to remove binding: {target}", status=409)
            for target in recorded:
                self.read_models.store.record_binding(entry.package_dir, target, bound=False)
        archive.set_archived("skills", entry.skill_ref, archived=archived)
        self.read_models.invalidate()
        return {"ok": True}

    def enable_skill(self, skill_ref: str, harness: str) -> dict[str, bool]:
        target = BindingTarget.parse(harness)
        entry = self.queries.require_entry(skill_ref)
        if entry.kind != "managed":
            raise MutationError(f"only managed skills can be toggled; this is {display_status(entry)}", status=400)
        if entry.package_path is None:
            raise MutationError("managed skill is missing its shared package path", status=500)
        if self.queries.archive and self.queries.archive.is_archived("skills", entry.skill_ref):
            raise MutationError("unarchive the skill before enabling it", status=409)
        adapter = self.read_models.require_enabled_adapter(str(target))
        adapter.enable_shared_package(entry.package_path, scope=target.scope)
        self._record_binding(entry.package_dir, target, bound=True)
        self.read_models.invalidate()
        return {"ok": True}

    def disable_skill(self, skill_ref: str, harness: str) -> dict[str, bool]:
        target = BindingTarget.parse(harness)
        entry = self.queries.require_entry(skill_ref)
        if entry.kind != "managed":
            raise MutationError(f"only managed skills can be toggled; this is {display_status(entry)}", status=400)
        if entry.package_dir is None:
            raise MutationError("managed skill is missing its package directory name", status=500)
        adapter = self.read_models.require_enabled_adapter(str(target))
        adapter.disable_shared_package(entry.package_dir, scope=target.scope)
        self._record_binding(entry.package_dir, target, bound=False)
        self.read_models.invalidate()
        return {"ok": True}

    def set_skill_all_harnesses(self, skill_ref: str, target: str) -> dict[str, object]:
        if target not in ("enabled", "disabled"):
            raise MutationError("target must be 'enabled' or 'disabled'", status=400)
        entry = self.queries.require_entry(skill_ref)
        if entry.kind != "managed":
            raise MutationError(
                f"only managed skills can be toggled; this is {display_status(entry)}",
                status=400,
            )
        if entry.package_dir is None:
            raise MutationError("managed skill is missing its package directory name", status=500)
        if target == "enabled" and entry.package_path is None:
            raise MutationError("managed skill is missing its shared package path", status=500)

        if target == "enabled" and self.queries.archive and self.queries.archive.is_archived("skills", entry.skill_ref):
            raise MutationError("unarchive the skill before enabling it", status=409)

        succeeded: list[str] = []
        failures: list[dict[str, str]] = []
        flipped_any = False

        # Bulk set-all only targets harnesses that are installed or otherwise
        # interactable. Enabling on an unavailable harness would write a
        # symlink into a folder no runtime reads, which is misleading.
        for adapter in self.read_models.enabled_installed_adapters():
            has_binding = adapter.has_binding(
                entry.package_dir,
                include_discovery=target == "disabled",
            )
            if target == "enabled" and has_binding:
                continue
            if target == "disabled" and not has_binding:
                continue
            try:
                if target == "enabled":
                    adapter.enable_shared_package(entry.package_path)  # type: ignore[arg-type]
                else:
                    adapter.disable_shared_package(entry.package_dir)
            except Exception as error:  # noqa: BLE001 — aggregate partial failures
                failures.append({"harness": adapter.harness, "error": str(error)})
                continue
            self._record_binding(entry.package_dir, adapter.harness, bound=target == "enabled")
            succeeded.append(adapter.harness)
            flipped_any = True

        if flipped_any:
            self.read_models.invalidate()

        return {
            "ok": not failures,
            "succeeded": succeeded,
            "failed": failures,
        }

    def update_skill_document(
        self,
        skill_ref: str,
        *,
        body: str,
        metadata: list[dict[str, str]] | dict[str, str] | None = None,
    ) -> dict[str, bool]:
        entry = self.queries.require_entry(skill_ref)
        if entry.kind == "unmanaged" and any(s.scope == "plugin" for s in entry.sightings):
            raise MutationError("plugin skills are read-only until adopted into Harness Asset Manager", status=400)
        package_root = self.queries.resolve_detail_package_root(entry)
        if package_root is None or not package_root.is_dir():
            raise MutationError(f"skill package root not found: {skill_ref}", status=404)

        if metadata is None:
            # Omitted metadata carries the current frontmatter forward, mirroring the
            # agents contract: an edit that does not mention metadata must never
            # silently strip keys the caller did not touch.
            _body, current_metadata = read_skill_document_and_metadata(package_root)
            metadata = [{"key": m["key"], "value": m["value"]} for m in current_metadata]

        rendered = render_skill_document(body=body, metadata=metadata)
        skill_file = package_root / "SKILL.md"

        if entry.package_path is not None and entry.kind == "managed":
            with file_lock(self.read_models.store.lock_path):
                atomic_write_text(skill_file, rendered)
        else:
            atomic_write_text(skill_file, rendered)

        self.read_models.invalidate()
        return {"ok": True}

    def create_skill(
        self,
        *,
        name: str,
        description: str,
        body: str = "",
        metadata: list[dict[str, str]] | None = None,
        harnesses: Iterable[str] = (),
    ) -> dict[str, object]:
        """Author a brand-new skill package in the shared store and bind it where asked.

        The package directory and the frontmatter `name` are written from the same slug
        on purpose: the specification requires them to match, so a skill created here
        opens with an empty standards check.

        Binding happens in this call rather than in a follow-up request, for the reason
        agent creation gives: a second call that failed would leave a skill nobody asked
        for, bound to nothing, with no undo. A harness that cannot take it is reported as
        a named failure instead — the package is already in the store by then.
        """
        slug = slugify_skill_name(name)
        if not slug:
            raise MutationError(f"cannot derive a skill name from {name!r}", status=400)
        if not description.strip():
            raise MutationError("description is required", status=400)
        if len(description.strip()) > DESCRIPTION_MAX_LENGTH:
            raise MutationError(
                f"description is {len(description.strip())} characters; the specification "
                f"allows {DESCRIPTION_MAX_LENGTH}",
                status=400,
            )

        entries: list[dict[str, str]] = [
            {"key": "name", "value": slug},
            {"key": "description", "value": description.strip()},
        ]
        for entry in metadata or []:
            key = str(entry.get("key", "")).strip()
            # `name` and `description` are owned by the fields above; a duplicate key
            # here would render twice and the second one would win on the next read.
            if not key or key in {"name", "description"}:
                continue
            entries.append({"key": key, "value": str(entry.get("value", ""))})

        document = render_skill_document(body=body, metadata=entries)

        with TemporaryDirectory(prefix="skill-create-") as work_dir:
            staged = Path(work_dir) / slug
            staged.mkdir()
            atomic_write_text(staged / "SKILL.md", document)
            try:
                ingested = self.read_models.store.ingest(
                    source_path=staged,
                    declared_name=slug,
                    source_kind="shared-store",
                    source_locator=f"shared-store:{slug}",
                )
            except ValueError as error:
                raise MutationError(str(error), status=409) from error

        bound: list[str] = []
        failures: list[dict[str, str]] = []
        for harness in dict.fromkeys(harnesses):
            try:
                target = BindingTarget.parse(harness)
                adapter = self.read_models.require_enabled_adapter(str(target))
                adapter.enable_shared_package(ingested, scope=target.scope)
            except Exception as error:  # noqa: BLE001 - aggregate partial failures
                failures.append({"harness": harness, "error": str(error)})
                continue
            self._record_binding(ingested.name, target, bound=True)
            bound.append(str(target))

        self.read_models.invalidate()
        return {
            "ok": not failures,
            "skillRef": f"shared:{ingested.name}",
            "name": slug,
            "packageDir": ingested.name,
            "boundHarnesses": bound,
            "harnessFailures": failures,
        }

    def manage_skill(self, skill_ref: str) -> dict[str, bool]:
        entry = self.queries.require_entry(skill_ref)
        if entry.kind != "unmanaged":
            raise MutationError(f"only unmanaged skills can be managed; this is {display_status(entry)}", status=400)
        self.manage_entry(entry)
        self.read_models.invalidate()
        return {"ok": True}

    def manage_entry(self, entry: InventoryEntry) -> Path:
        """Adopt an already-scanned unmanaged entry.

        The auto-adoption reconciler uses this after it has made its own safety
        decision. Keeping the filesystem operation here ensures manual and
        automatic adoption use the same ingest-and-bind semantics.
        """
        return self._manage_entry(entry)

    def enable_managed_package(self, package_path: Path, harness: str) -> None:
        """Bind a package already established as managed by the caller.

        Auto-adoption calls this while holding its reconciliation lock. Re-querying
        inventory there would recursively invoke reconciliation and deadlock on the
        same lock, so this path uses the package path returned by adoption instead.
        """
        target = BindingTarget.parse(harness)
        if self.queries.archive and self.queries.archive.is_archived("skills", f"shared:{package_path.name}"):
            raise MutationError("unarchive the skill before enabling it", status=409)
        adapter = self.read_models.require_enabled_adapter(str(target))
        adapter.enable_shared_package(package_path, scope=target.scope)
        # Safe despite the caller's reconciliation lock: that is a different lock from
        # the manifest's, and store.ingest() already takes the manifest lock on this
        # same path during adoption.
        self._record_binding(package_path.name, target, bound=True)
        self.read_models.invalidate()

    def manage_all_skills(self) -> dict[str, object]:
        inventory = self.queries.inventory()
        managed_count = 0
        skipped_count = 0
        failures: list[dict[str, str]] = []

        for entry in inventory.entries:
            if not can_manage(entry):
                skipped_count += 1
                continue
            try:
                self.manage_entry(entry)
                managed_count += 1
            except MutationError as error:
                failures.append({
                    "skillRef": entry.skill_ref,
                    "name": entry.name,
                    "error": str(error),
                })

        if managed_count:
            self.read_models.invalidate()

        return {
            "ok": not failures,
            "managedCount": managed_count,
            "skippedCount": skipped_count,
            "failures": failures,
        }

    def update_skill(self, skill_ref: str) -> dict[str, bool]:
        entry = self.queries.require_entry(skill_ref)
        if not can_update(entry):
            if has_local_changes(entry):
                raise MutationError("Local changes detected. Source updates are disabled.", status=400)
            raise MutationError("skill cannot be updated from its source", status=400)
        if entry.package_dir is None:
            raise MutationError("managed skill is missing its package directory name", status=500)
        with TemporaryDirectory(prefix="skill-update-") as work_dir:
            fetched = self.source_fetcher.fetch_package(
                source_kind=entry.source.kind,
                source_locator=entry.source.locator,
                work_dir=Path(work_dir),
            )
            try:
                self.read_models.store.update(
                    entry.package_dir,
                    source_path=fetched.package_path,
                    source_ref=fetched.source_ref,
                    source_path_hint=fetched.source_path,
                )
            except ValueError as error:
                raise MutationError(str(error), status=409) from error
        self.read_models.invalidate()
        return {"ok": True}

    def unmanage_skill(self, skill_ref: str) -> dict[str, bool]:
        entry = self.queries.require_entry(skill_ref)
        if not can_stop_managing(entry):
            raise MutationError(
                f"only managed shared-store skills can be moved back to unmanaged; this is {display_status(entry)}",
                status=400,
            )
        if entry.package_dir is None or entry.package_path is None:
            raise MutationError("managed skill is missing its shared package metadata", status=500)

        enabled_bindings, disabled_bindings = self._partition_bound_adapters(entry)
        if disabled_bindings:
            raise MutationError(
                "cannot stop managing while disabled harnesses still have bindings: "
                f"{self._describe_harnesses(disabled_bindings)}; re-enable support or clean them manually",
                status=409,
            )
        if not enabled_bindings:
            raise MutationError("turn on at least one harness before stopping management", status=400)

        try:
            self.read_models.store.ensure_deletable(entry.package_dir)
        except ValueError as error:
            raise MutationError(str(error), status=409) from error

        for _target, adapter, scope in enabled_bindings:
            adapter.prepare_materialize(entry.package_dir, entry.package_path, scope=scope)

        for _target, adapter, scope in enabled_bindings:
            adapter.materialize_binding(entry.package_dir, entry.package_path, scope=scope)

        try:
            self.read_models.store.delete(entry.package_dir)
        except ValueError as error:
            raise MutationError(str(error), status=409) from error
        self.read_models.invalidate()
        return {"ok": True}

    def delete_skill(self, skill_ref: str) -> dict[str, bool]:
        entry = self.queries.require_entry(skill_ref)
        if not can_delete(entry):
            raise MutationError(
                f"skill has no deletable harness copy; this is {display_status(entry)}",
                status=400,
            )

        if entry.kind == "unmanaged":
            targets: list[tuple[SkillsHarnessAdapter, Path]] = []
            seen_paths: set[Path] = set()
            for sighting in entry.sightings:
                if (
                    sighting.kind != "harness"
                    or sighting.harness is None
                    or read_only_sighting(sighting.harness, sighting.scope)
                    or sighting.detail
                    or sighting.path is None
                ):
                    continue
                adapter = self.read_models.find_adapter(sighting.harness)
                if adapter is None:
                    raise MutationError(
                        f"harness adapter is unavailable for {sighting.harness}",
                        status=409,
                    )
                path = sighting.path
                if path in seen_paths:
                    continue
                seen_paths.add(path)
                targets.append((adapter, path))

            if not targets:
                raise MutationError("skill has no deletable harness copy", status=400)

            # Validate every copy before removing any of them, so a conflict in one
            # harness never leaves the same unmanaged skill half-deleted elsewhere.
            for adapter, path in targets:
                adapter.prepare_remove_local_copy(path)
            for adapter, path in targets:
                adapter.remove_local_copy(path)
            self.read_models.invalidate()
            if self.asset_tags is not None:
                try:
                    surviving = self.queries._inventory_snapshot().find(entry.skill_ref)
                except Exception:  # noqa: BLE001
                    logger.exception("Could not check whether deleted skill %s survives", entry.skill_ref)
                else:
                    if surviving is None:
                        self.asset_tags.try_delete_tags_for_ref("skills", entry.skill_ref)
            return {"ok": True}

        if entry.package_dir is None:
            raise MutationError("managed skill is missing its package directory name", status=500)

        enabled_bindings, disabled_bindings = self._partition_bound_adapters(entry)
        if disabled_bindings:
            raise MutationError(
                "cannot delete while disabled harnesses still have bindings: "
                f"{self._describe_harnesses(disabled_bindings)}; re-enable support or clean them manually",
                status=409,
            )
        try:
            self.read_models.store.ensure_deletable(entry.package_dir)
        except ValueError as error:
            raise MutationError(str(error), status=409) from error
        for _target, adapter, scope in enabled_bindings:
            adapter.prepare_remove(entry.package_dir, scope=scope, package_path=entry.package_path)
        for _target, adapter, scope in enabled_bindings:
            adapter.remove_binding(entry.package_dir, scope=scope, package_path=entry.package_path)
        try:
            self.read_models.store.delete(entry.package_dir)
        except ValueError as error:
            raise MutationError(str(error), status=409) from error
        if self.asset_tags is not None:
            self.asset_tags.try_delete_tags_for_ref("skills", entry.skill_ref)
        if self.queries.archive is not None:
            self.queries.archive.set_archived("skills", entry.skill_ref, archived=False)
        self.read_models.invalidate()
        return {"ok": True}

    def install_skill(self, *, source_kind: str, source_locator: str) -> dict[str, bool]:
        with TemporaryDirectory(prefix="skill-install-") as work_dir:
            fetched = self.source_fetcher.fetch_package(
                source_kind=source_kind,
                source_locator=source_locator,
                work_dir=Path(work_dir),
            )
            package = parse_skill_package(
                fetched.package_path,
                default_source=SourceDescriptor(kind=source_kind, locator=source_locator),
            )
            try:
                self.read_models.store.ingest(
                    source_path=fetched.package_path,
                    declared_name=package.declared_name,
                    source_kind=source_kind,
                    source_locator=source_locator,
                    source_ref=fetched.source_ref,
                    source_path_hint=fetched.source_path,
                )
            except ValueError as error:
                raise MutationError(str(error), status=409) from error
        self.read_models.invalidate()
        return {"ok": True}

    def _manage_entry(self, entry: InventoryEntry) -> Path:
        harness_sightings = [s for s in entry.sightings if s.kind == "harness" and s.path is not None]
        if not harness_sightings:
            raise MutationError("no local skill copy found to manage", status=400)
        source = harness_sightings[0].source
        if source.is_source_backed:
            source_kind, source_locator = source.kind, source.locator
        else:
            source_kind = "centralized"
            source_locator = f"centralized:{entry.name}"

        # Pre-flight check: ensure all required adapters are enabled and installed
        # before mutating the central store or creating bindings.
        for sighting in harness_sightings:
            if not (sighting.harness == "fx" and read_only_sighting(sighting.harness, sighting.scope)):
                self.read_models.require_enabled_adapter(sighting.harness)
        try:
            ingested = self.read_models.store.ingest(
                source_path=harness_sightings[0].path,
                declared_name=entry.name,
                source_kind=source_kind,
                source_locator=source_locator,
                origin_harness=_origin_harness_for_entry(harness_sightings),
            )
        except ValueError as error:
            raise MutationError(str(error), status=409) from error
        canonical_bound_harnesses: set[str] = set()
        adopted_copies: list[tuple[SkillsHarnessAdapter, str, str | None]] = []
        try:
            for sighting in harness_sightings:
                if sighting.scope == "canonical":
                    adapter = self.read_models.require_enabled_adapter(sighting.harness)
                    target = BindingTarget.parse(sighting.harness)
                    adapter.adopt_local_copy(
                        existing_dir=sighting.path,
                        package_path=ingested,
                        scope=target.scope,
                    )
                    adopted_copies.append((adapter, ingested.name, target.scope))
                    canonical_bound_harnesses.add(str(target))
            for sighting in harness_sightings:
                target = BindingTarget.parse(sighting.harness)
                if str(target) in canonical_bound_harnesses or (
                    target.harness == "fx" and read_only_sighting(sighting.harness, sighting.scope)
                ):
                    continue
                adapter = self.read_models.require_enabled_adapter(sighting.harness)
                adapter.enable_shared_package(ingested, scope=target.scope)
                canonical_bound_harnesses.add(str(target))
        except Exception:
            # Adoption is one transaction from the user's perspective.  Restore
            # every physical Bot copy that was already replaced before removing
            # the newly-ingested canonical package.  The restore is best effort so
            # the original mutation error remains the useful one to the caller.
            for adapter, package_dir, scope in reversed(adopted_copies):
                try:
                    adapter.materialize_binding(package_dir, ingested, scope=scope)
                except Exception:
                    pass
            try:
                self.read_models.store.delete(ingested.name)
            except Exception:
                pass
            raise
        # Adoption binds every harness the skill was already sitting in; record that
        # as intent so a synced store can rebuild it, not just the store contents.
        for bound_harness in sorted(canonical_bound_harnesses):
            self._record_binding(ingested.name, bound_harness, bound=True)
        if self.asset_tags is not None:
            existing_tags = self.asset_tags.get_tags("skills", entry.skill_ref)
            if existing_tags:
                self.asset_tags.set_tags("skills", f"shared:{ingested.name}", existing_tags)
        return ingested

    def _partition_bound_adapters(
        self,
        entry: InventoryEntry,
    ) -> tuple[
        list[tuple[str, SkillsHarnessAdapter, str | None]],
        list[tuple[str, SkillsHarnessAdapter, str | None]],
    ]:
        enabled = set(self.read_models.enabled_harnesses())
        enabled_bindings: list[tuple[str, SkillsHarnessAdapter, str | None]] = []
        disabled_bindings: list[tuple[str, SkillsHarnessAdapter, str | None]] = []
        seen: set[tuple[str, str | None]] = set()

        # Harness-wide bindings must be checked independently of the visible
        # inventory: a harness disabled in Settings is deliberately omitted from
        # scans, but its existing link still has to block a destructive operation.
        for adapter in self.read_models.all_adapters():
            if not adapter.has_binding(entry.package_dir or "", include_discovery=False):
                continue
            target = BindingTarget(adapter.harness)
            seen.add((target.harness, target.scope))
            item = (str(target), adapter, target.scope)
            (enabled_bindings if target.harness in enabled else disabled_bindings).append(item)

        # Scoped bindings have no adapter-level default path, so their exact target
        # is carried by the canonical sighting produced by the profile root.
        for sighting in entry.sightings:
            if sighting.kind != "harness" or sighting.harness is None:
                continue
            target = BindingTarget.parse(sighting.harness)
            key = (target.harness, target.scope)
            if key in seen:
                continue
            adapter = self.read_models.find_adapter(str(target))
            if adapter is None or not adapter.has_binding(
                entry.package_dir or "", scope=target.scope, include_discovery=False
            ):
                continue
            seen.add(key)
            item = (str(target), adapter, target.scope)
            if target.harness in enabled:
                enabled_bindings.append(item)
            else:
                disabled_bindings.append(item)
        return enabled_bindings, disabled_bindings

    def _describe_harnesses(
        self, bindings: list[tuple[str, SkillsHarnessAdapter, str | None]]
    ) -> str:
        return ", ".join(
            f"{adapter.label}{f' ({target})' if scope is not None else ''}"
            for target, adapter, scope in bindings
        )


def _origin_harness_for_entry(harness_sightings) -> str | None:
    for sighting in harness_sightings:
        if sighting.scope == "canonical":
            return sighting.harness
    return harness_sightings[0].harness if harness_sightings else None
