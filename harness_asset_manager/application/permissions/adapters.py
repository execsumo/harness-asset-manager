from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from harness_asset_manager.atomic_files import atomic_write_text, file_lock
from harness_asset_manager.config_document import (
    ConfigDocumentError,
    dump_config_document,
    empty_config_document,
    load_config_document,
)
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness import (
    ConfigSubtreeBindingProfile,
    HarnessDefinition,
    HarnessKernelService,
    ResolutionContext,
)
from harness_asset_manager.harness.contracts import is_cli_available

from .contracts import (
    PermissionHarnessAdapter,
    PermissionHarnessScan,
    PermissionHarnessStatus,
    PermissionObservedEntry,
)
from .default_policy import DefaultPolicyStore, default_policy_path
from .mappers import PermissionMapper, RawPermissionEntry, get_mapper
from .store import PermissionSpec


class FileBackedPermissionsAdapter(PermissionHarnessAdapter):
    def __init__(
        self,
        *,
        definition: HarnessDefinition,
        profile: ConfigSubtreeBindingProfile,
        context: ResolutionContext,
    ) -> None:
        self.harness = definition.harness
        self.label = definition.label
        self.logo_key = definition.logo_key
        self.config_path = profile.resolve_config_path(context)
        self._install_probe = definition.install_probe
        self._path_env = context.env.get("PATH")
        self._file_format = profile.file_format
        self._write_subtree_path = profile.subtree_path
        self._env = context.env
        self._mapper: PermissionMapper = get_mapper(profile.codec)

    def status(self) -> PermissionHarnessStatus:
        installed = self._is_installed()
        config_present = self.config_path.is_file()
        return PermissionHarnessStatus(
            harness=self.harness,
            label=self.label,
            logo_key=self.logo_key,
            installed=installed,
            config_path=self.config_path,
            config_present=config_present,
            permissions_writable=True,
        )

    def scan(self, specs: tuple[PermissionSpec, ...]) -> PermissionHarnessScan:
        status = self.status()
        specs_by_id = {spec.id: spec for spec in specs}
        entries: list[PermissionObservedEntry] = []
        seen_ids: set[str] = set()
        scan_issue: str | None = None

        try:
            raw_entries = self._read_entries(specs) if status.config_present else ()
        except MutationError as error:
            raw_entries = ()
            scan_issue = str(error)

        for raw in raw_entries:
            if raw.decision != "deny":
                continue
            seen_ids.add(raw.id)
            parsed_spec: PermissionSpec | None = None
            parse_issue: str | None = None
            try:
                parsed_spec = self._mapper.dict_to_spec(
                    raw.decision,
                    raw.scope,
                    raw.pattern,
                    raw.payload,
                )
            except Exception as error:  # noqa: BLE001
                parse_issue = str(error)

            managed_spec = specs_by_id.get(raw.id)
            if managed_spec is None:
                entries.append(
                    PermissionObservedEntry(
                        id=raw.id,
                        decision=raw.decision,
                        state="unmanaged",
                        raw_payload=dict(raw.payload),
                        parsed_spec=parsed_spec,
                        parse_issue=parse_issue,
                    )
                )
                continue

            if parse_issue is not None:
                entries.append(
                    PermissionObservedEntry(
                        id=raw.id,
                        decision=raw.decision,
                        state="drifted",
                        raw_payload=dict(raw.payload),
                        parsed_spec=parsed_spec,
                        drift_detail=parse_issue,
                        parse_issue=parse_issue,
                    )
                )
                continue

            is_repr, reason, caveat = self._mapper.representable(managed_spec)
            if not is_repr:
                entries.append(
                    PermissionObservedEntry(
                        id=raw.id,
                        decision=raw.decision,
                        state="unsupported",
                        raw_payload=dict(raw.payload),
                        parsed_spec=parsed_spec,
                        drift_detail=reason,
                        caveat=caveat,
                    )
                )
                continue

            expected = _normalize_payload(self._mapper.spec_to_dict(managed_spec))
            actual = _normalize_payload(dict(raw.payload))
            if expected == actual and managed_spec.decision == raw.decision and managed_spec.scope == raw.scope:
                entries.append(
                    PermissionObservedEntry(
                        id=raw.id,
                        decision=raw.decision,
                        state="managed",
                        raw_payload=dict(raw.payload),
                        parsed_spec=parsed_spec,
                        caveat=caveat,
                    )
                )
            else:
                drift_parts = []
                if managed_spec.decision != raw.decision:
                    drift_parts.append(f"decision: expected={managed_spec.decision}, actual={raw.decision}")
                if managed_spec.scope != raw.scope:
                    drift_parts.append(f"scope: expected={managed_spec.scope}, actual={raw.scope}")
                if expected != actual:
                    drift_parts.append(_drift_detail(expected, actual))
                entries.append(
                    PermissionObservedEntry(
                        id=raw.id,
                        decision=raw.decision,
                        state="drifted",
                        raw_payload=dict(raw.payload),
                        parsed_spec=parsed_spec,
                        drift_detail="; ".join(drift_parts) or "value mismatch",
                        caveat=caveat,
                    )
                )

        for spec in specs:
            if spec.id in seen_ids:
                continue
            is_repr, reason, caveat = self._mapper.representable(spec)
            if not is_repr:
                entries.append(
                    PermissionObservedEntry(
                        id=spec.id,
                        decision=spec.decision,
                        state="unsupported",
                        parsed_spec=spec,
                        drift_detail=reason,
                        caveat=caveat,
                    )
                )
            else:
                entries.append(
                    PermissionObservedEntry(
                        id=spec.id,
                        decision=spec.decision,
                        state="missing",
                        parsed_spec=spec,
                        caveat=caveat,
                    )
                )

        return PermissionHarnessScan(
            harness=self.harness,
            label=self.label,
            logo_key=self.logo_key,
            installed=status.installed,
            config_present=status.config_present,
            config_path=self.config_path,
            scan_issue=scan_issue,
            entries=tuple(entries),
        )

    def has_binding(self, id: str) -> bool:
        specs = ()
        try:
            from harness_asset_manager.application.permissions.store import (
                PermissionStore,
            )
            from harness_asset_manager.paths import resolve_app_paths
            app_paths = resolve_app_paths(self._env)
            store = PermissionStore(app_paths.permissions_store_manifest)
            specs = store.list_managed()
        except Exception:
            pass
        return any(raw.id == id for raw in self._read_entries(specs))

    def enable_permission(self, spec: PermissionSpec) -> None:
        is_repr, reason, caveat = self._mapper.representable(spec)
        if not is_repr:
            raise MutationError(f"Permission not supported on {self.label}: {reason}", status=400)

        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        policies = self._policy_store()
        with file_lock(self._lock_path(self.config_path)):
            document = self._load_document(self.config_path)
            record = policies.get(self.harness)
            legacy = record is None and self._holds_rules_the_app_wrote(document)
            record = self._mapper.enable_permission(document, spec, policy=record, legacy=legacy)
            atomic_write_text(self.config_path, self._dump_document(document), follow_symlinks=True)
            policies.put(self.harness, record)

    def disable_permission(self, id: str) -> None:
        if not self.config_path.is_file():
            return
        spec = self._get_managed_spec(id)
        policies = self._policy_store()
        with file_lock(self._lock_path(self.config_path)):
            document = self._load_document(self.config_path)
            record = policies.get(self.harness)
            try:
                changed = self._mapper.disable_permission(document, id, spec=spec, policy=record)
            except MutationError as error:
                raise MutationError(f"{self.config_path}: {error}", status=error.status) from error
            if changed:
                atomic_write_text(self.config_path, self._dump_document(document), follow_symlinks=True)
                if record is not None and self._mapper.denylist_empty(document):
                    policies.clear(self.harness)

    def invalidate(self) -> None:
        return None

    def _is_installed(self) -> bool:
        return is_cli_available(self._install_probe, path=self._path_env)

    def _lock_path(self, config_path: Path) -> Path:
        return config_path.with_suffix(config_path.suffix + ".lock")

    def _load_document(self, config_path: Path) -> dict[str, object]:
        """The whole config file, as a document that remembers how to re-emit itself.

        Comment and formatting preservation lives in ``config_document``; every family
        that writes a harness config shares it, because they share the files.
        """
        if not config_path.is_file():
            return empty_config_document(self._file_format)
        try:
            return load_config_document(
                config_path.read_text(encoding="utf-8"), file_format=self._file_format
            )
        except ConfigDocumentError as error:
            raise MutationError(
                f"{self.harness} config file is {error}",
                status=409,
            ) from error

    def _dump_document(self, document: Mapping[str, object]) -> str:
        return dump_config_document(document, file_format=self._file_format)

    def _read_entries(self, specs: tuple[PermissionSpec, ...] = ()) -> tuple[RawPermissionEntry, ...]:
        if not self.config_path.is_file():
            return ()
        document = self._load_document(self.config_path)
        return tuple(self._mapper.read_entries(document, specs))

    def _policy_store(self) -> DefaultPolicyStore:
        from harness_asset_manager.paths import resolve_app_paths

        return DefaultPolicyStore(default_policy_path(resolve_app_paths(self._env).permissions_store_manifest))

    def _holds_rules_the_app_wrote(self, document: dict[str, object]) -> bool:
        """Whether the file already holds a rule the app enabled (not one it adopted)."""
        specs = self._managed_specs()
        written = {spec.id for spec in specs if not spec.id.startswith("manual:")}
        return any(entry.id in written for entry in self._mapper.read_entries(document, specs))

    def _managed_specs(self) -> tuple[PermissionSpec, ...]:
        try:
            from harness_asset_manager.application.permissions.store import (
                PermissionStore,
            )
            from harness_asset_manager.paths import resolve_app_paths
            app_paths = resolve_app_paths(self._env)
            return PermissionStore(app_paths.permissions_store_manifest).list_managed()
        except Exception:
            return ()

    def _get_managed_spec(self, id: str) -> PermissionSpec | None:
        try:
            from harness_asset_manager.application.permissions.store import (
                PermissionStore,
            )
            from harness_asset_manager.paths import resolve_app_paths
            app_paths = resolve_app_paths(self._env)
            store = PermissionStore(app_paths.permissions_store_manifest)
            return store.get_managed(id)
        except Exception:
            return None


def build_permissions_adapters(
    kernel: HarnessKernelService,
) -> tuple[FileBackedPermissionsAdapter, ...]:
    return tuple(
        FileBackedPermissionsAdapter(
            definition=binding.definition,
            profile=binding.profile,
            context=kernel.context,
        )
        for binding in kernel.bindings_for_family("permissions")
        if isinstance(binding.profile, ConfigSubtreeBindingProfile)
    )


def _normalize_payload(value: object) -> object:
    if isinstance(value, dict):
        normalized = {
            key: _normalize_payload(item)
            for key, item in value.items()
            if not _is_semantic_default(key, item)
        }
        return {key: normalized[key] for key in sorted(normalized)}
    if isinstance(value, list):
        return [_normalize_payload(item) for item in value]
    return value


def _is_semantic_default(key: str, value: object) -> bool:
    return False


def _drift_detail(expected: object, actual: object) -> str:
    if not isinstance(expected, dict) or not isinstance(actual, dict):
        return "value mismatch"
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    changed = sorted(
        key for key in set(expected) & set(actual) if expected[key] != actual[key]
    )
    parts: list[str] = []
    if missing:
        parts.append(f"missing={','.join(missing)}")
    if extra:
        parts.append(f"extra={','.join(extra)}")
    if changed:
        parts.append(f"changed={','.join(changed)}")
    return "; ".join(parts) or "value mismatch"


__all__ = ["FileBackedPermissionsAdapter", "build_permissions_adapters"]
