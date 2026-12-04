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
    HookHarnessAdapter,
    HookHarnessScan,
    HookHarnessStatus,
    HookObservedEntry,
)
from .mappers import HookMapper, RawHookEntry, get_mapper
from .store import HookSpec


class FileBackedHooksAdapter(HookHarnessAdapter):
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
        self._discovery_config_paths = profile.resolve_discovery_config_paths(context)
        self._install_probe = definition.install_probe
        self._path_env = context.env.get("PATH")
        self._file_format = profile.file_format
        self._write_subtree_path = profile.subtree_path
        self._env = context.env
        self._mapper: HookMapper = get_mapper(profile.codec)

    def status(self) -> HookHarnessStatus:
        installed = self._is_installed()
        config_present = any(path.is_file() for path in self._discovery_config_paths)
        return HookHarnessStatus(
            harness=self.harness,
            label=self.label,
            logo_key=self.logo_key,
            installed=installed,
            config_path=self.config_path,
            config_present=config_present,
            hooks_writable=True,
        )

    def scan(self, specs: tuple[HookSpec, ...]) -> HookHarnessScan:
        status = self.status()
        specs_by_id = {spec.id: spec for spec in specs}
        entries: list[HookObservedEntry] = []
        seen_ids: set[str] = set()
        scan_issue: str | None = None

        try:
            raw_entries = self._read_entries(specs) if status.config_present else ()
        except MutationError as error:
            raw_entries = ()
            scan_issue = str(error)

        for raw in raw_entries:
            seen_ids.add(raw.id)
            parsed_spec: HookSpec | None = None
            parse_issue: str | None = None
            try:
                parsed_spec = self._mapper.dict_to_spec(
                    raw.event,
                    raw.match,
                    raw.payload,
                )
            except Exception as error:  # noqa: BLE001
                parse_issue = str(error)

            managed_spec = specs_by_id.get(raw.id)
            if managed_spec is None:
                entries.append(
                    HookObservedEntry(
                        id=raw.id,
                        event=raw.event,
                        state="unmanaged",
                        raw_payload=dict(raw.payload),
                        parsed_spec=parsed_spec,
                        parse_issue=parse_issue,
                    )
                )
                continue

            if parse_issue is not None:
                entries.append(
                    HookObservedEntry(
                        id=raw.id,
                        event=raw.event,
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
                    HookObservedEntry(
                        id=raw.id,
                        event=raw.event,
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
            if expected == actual and managed_spec.event == raw.event and managed_spec.match == raw.match:
                entries.append(
                    HookObservedEntry(
                        id=raw.id,
                        event=raw.event,
                        state="managed",
                        raw_payload=dict(raw.payload),
                        parsed_spec=parsed_spec,
                        caveat=caveat,
                    )
                )
            else:
                drift_parts = []
                if managed_spec.event != raw.event:
                    drift_parts.append(f"event: expected={managed_spec.event}, actual={raw.event}")
                if managed_spec.match != raw.match:
                    drift_parts.append(f"match: expected={managed_spec.match}, actual={raw.match}")
                if expected != actual:
                    drift_parts.append(_drift_detail(expected, actual))
                entries.append(
                    HookObservedEntry(
                        id=raw.id,
                        event=raw.event,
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
                    HookObservedEntry(
                        id=spec.id,
                        event=spec.event,
                        state="unsupported",
                        parsed_spec=spec,
                        drift_detail=reason,
                        caveat=caveat,
                    )
                )
            else:
                entries.append(
                    HookObservedEntry(
                        id=spec.id,
                        event=spec.event,
                        state="missing",
                        parsed_spec=spec,
                        caveat=caveat,
                    )
                )

        return HookHarnessScan(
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
            from harness_asset_manager.application.hooks.store import HookStore
            from harness_asset_manager.paths import resolve_app_paths
            app_paths = resolve_app_paths(self._env)
            store = HookStore(app_paths.hooks_store_manifest)
            specs = store.list_managed()
        except Exception:
            pass
        return any(raw.id == id for raw in self._read_entries(specs))

    def enable_hook(self, spec: HookSpec, *, replaces: HookSpec | None = None) -> None:
        is_repr, reason, caveat = self._mapper.representable(spec)
        if not is_repr:
            raise MutationError(f"Hook not supported on {self.label}: {reason}", status=400)

        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        with file_lock(self._lock_path(self.config_path)):
            document = self._load_document(self.config_path)
            if replaces is not None:
                self._mapper.disable_hook(document, spec.id, replaces)
            self._mapper.enable_hook(document, spec)
            atomic_write_text(self.config_path, self._dump_document(document), follow_symlinks=True)

    def disable_hook(self, id: str) -> None:
        spec = self._get_managed_spec(id)
        paths = [path for path in self._discovery_config_paths if path.is_file()]
        # Resolve every file before writing any, so a hook that is ambiguous in one
        # file is refused without having already been removed from another.
        for path in paths:
            try:
                self._mapper.disable_hook(self._load_document(path), id, spec)
            except MutationError as error:
                raise MutationError(f"{path}: {error}", status=error.status) from error
        for path in paths:
            with file_lock(self._lock_path(path)):
                document = self._load_document(path)
                if self._mapper.disable_hook(document, id, spec):
                    atomic_write_text(path, self._dump_document(document), follow_symlinks=True)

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

    def _read_entries(self, specs: tuple[HookSpec, ...] = ()) -> tuple[RawHookEntry, ...]:
        raw_entries: list[RawHookEntry] = []
        seen_ids: set[str] = set()
        for path in self._discovery_config_paths:
            if not path.is_file():
                continue
            document = self._load_document(path)
            for entry in self._mapper.read_entries(document, specs):
                if entry.id not in seen_ids:
                    seen_ids.add(entry.id)
                    raw_entries.append(entry)
        return tuple(raw_entries)

    def _get_managed_spec(self, id: str) -> HookSpec | None:
        try:
            from harness_asset_manager.application.hooks.store import HookStore
            from harness_asset_manager.paths import resolve_app_paths
            app_paths = resolve_app_paths(self._env)
            store = HookStore(app_paths.hooks_store_manifest)
            return store.get_managed(id)
        except Exception:
            return None


def build_hooks_adapters(
    kernel: HarnessKernelService,
) -> tuple[FileBackedHooksAdapter, ...]:
    return tuple(
        FileBackedHooksAdapter(
            definition=binding.definition,
            profile=binding.profile,
            context=kernel.context,
        )
        for binding in kernel.bindings_for_family("hooks")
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
    if key == "type" and value == "command":
        return True
    # ``id`` is harness-asset-manager bookkeeping, not hook behavior. Excluding it from
    # the drift comparison lets a promoted (adopted) external hook — whose raw
    # payload has no id — read back as managed rather than drifted. Drift is only
    # ever compared between entries already matched by id, so this is neutral for
    # hooks that harness-asset-manager itself wrote.
    if key == "id":
        return True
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


__all__ = ["FileBackedHooksAdapter", "build_hooks_adapters"]
