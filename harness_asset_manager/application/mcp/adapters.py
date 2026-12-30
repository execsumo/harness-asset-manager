from __future__ import annotations

from collections.abc import MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from harness_asset_manager.atomic_files import atomic_write_text, file_lock
from harness_asset_manager.config_document import (
    ConfigDocumentError,
    dump_config_document,
    empty_config_document,
    load_config_document,
    new_subtree,
)
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness import (
    ConfigSubtreeBindingProfile,
    HarnessDefinition,
    HarnessKernelService,
    ResolutionContext,
    SubtreePath,
)

from .contracts import (
    McpHarnessAdapter,
    McpHarnessScan,
    McpHarnessStatus,
    McpObservedEntry,
)
from .mappers import TransportMapper, get_mapper
from .store import McpServerSpec, McpSource


@dataclass(frozen=True)
class _RawEntry:
    name: str
    payload: dict[str, object]
    config_path: Path
    subtree_path: SubtreePath


class FileBackedMcpAdapter(McpHarnessAdapter):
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
        self._definition = definition
        self._context = context
        self._file_format = profile.file_format
        self._write_subtree_path = profile.subtree_path
        self._read_subtree_paths = profile.resolve_discovery_subtree_paths(context)
        self._mapper: TransportMapper = get_mapper(profile.codec)
        self._capability_probe = profile.capability_probe
        self._capability_unavailable_reason = profile.capability_unavailable_reason

    def status(self) -> McpHarnessStatus:
        installed = self._is_installed()
        config_present = any(path.is_file() for path in self._discovery_config_paths)
        mcp_writable, unavailable_reason = self._mcp_write_capability(installed=installed)
        return McpHarnessStatus(
            harness=self.harness,
            label=self.label,
            logo_key=self.logo_key,
            installed=installed,
            config_path=self.config_path,
            config_present=config_present,
            mcp_writable=mcp_writable,
            mcp_unavailable_reason=unavailable_reason,
        )

    def scan(self, specs: tuple[McpServerSpec, ...]) -> McpHarnessScan:
        status = self.status()
        specs_by_name = {spec.name: spec for spec in specs}
        entries: list[McpObservedEntry] = []
        seen_names: set[str] = set()
        scan_issue: str | None = None

        try:
            raw_entries = self._read_entries() if status.config_present else ()
        except MutationError as error:
            raw_entries = ()
            scan_issue = str(error)
        for raw in raw_entries:
            seen_names.add(raw.name)
            parsed_spec: McpServerSpec | None = None
            parse_issue: str | None = None
            try:
                parsed_spec = self._mapper.dict_to_spec(
                    raw.name,
                    raw.payload,
                    source=McpSource.adopted(self.harness, raw.name),
                )
            except Exception as error:  # noqa: BLE001
                parse_issue = str(error)

            managed_spec = specs_by_name.get(raw.name)
            if managed_spec is None:
                entries.append(
                    McpObservedEntry(
                        name=raw.name,
                        state="unmanaged",
                        raw_payload=dict(raw.payload),
                        parsed_spec=parsed_spec,
                        parse_issue=parse_issue,
                    )
                )
                continue

            if parse_issue is not None:
                entries.append(
                    McpObservedEntry(
                        name=raw.name,
                        state="drifted",
                        raw_payload=dict(raw.payload),
                        parsed_spec=parsed_spec,
                        drift_detail=parse_issue,
                        parse_issue=parse_issue,
                    )
                )
                continue

            try:
                expected = _normalize_payload(self._mapper.spec_to_dict(managed_spec))
            except MutationError as error:
                entries.append(
                    McpObservedEntry(
                        name=raw.name,
                        state="drifted",
                        raw_payload=dict(raw.payload),
                        parsed_spec=parsed_spec,
                        drift_detail=str(error),
                    )
                )
                continue
            actual = _normalize_payload(dict(raw.payload))
            if expected == actual:
                entries.append(
                    McpObservedEntry(
                        name=raw.name,
                        state="managed",
                        raw_payload=dict(raw.payload),
                        parsed_spec=parsed_spec,
                    )
                )
            else:
                entries.append(
                    McpObservedEntry(
                        name=raw.name,
                        state="drifted",
                        raw_payload=dict(raw.payload),
                        parsed_spec=parsed_spec,
                        drift_detail=_drift_detail(expected, actual),
                    )
                )

        for spec in specs:
            if spec.name in seen_names:
                continue
            entries.append(
                McpObservedEntry(
                    name=spec.name,
                    state="missing",
                    parsed_spec=spec,
                )
            )

        return McpHarnessScan(
            harness=self.harness,
            label=self.label,
            logo_key=self.logo_key,
            installed=status.installed,
            config_present=status.config_present,
            config_path=self.config_path,
            mcp_writable=status.mcp_writable,
            mcp_unavailable_reason=status.mcp_unavailable_reason,
            scan_issue=scan_issue,
            entries=tuple(entries),
        )

    def has_binding(self, name: str) -> bool:
        return any(raw.name == name for raw in self._read_entries())

    def enable_server(self, spec: McpServerSpec) -> None:
        self._require_mcp_writable()
        with file_lock(self._lock_path(self.config_path)):
            document = self._load_document(self.config_path)
            subtree = self._ensure_subtree(document, self._write_subtree_path)
            self._guard_entry(subtree, spec.name)
            subtree[spec.name] = self._mapper.spec_to_dict(spec)
            for subtree_path in self._read_subtree_paths:
                if subtree_path != self._write_subtree_path:
                    self._remove_from_subtree(document, subtree_path, spec.name)
            atomic_write_text(self.config_path, self._dump_document(document), follow_symlinks=True)
        self._remove_from_noncanonical_config_paths(spec.name)

    def verify_archive_binding(self, spec: McpServerSpec) -> None:
        occurrences = 0
        for config_path in self._discovery_config_paths:
            if not config_path.is_file():
                continue
            document = self._load_document(config_path)
            for subtree_path in self._read_subtree_paths:
                subtree = self._read_subtree(document, subtree_path)
                if spec.name not in subtree:
                    continue
                occurrences += 1
                payload = subtree[spec.name]
                # Built only for an entry that exists: a harness that cannot express
                # this server must not block archiving it.
                expected = _normalize_payload(self._mapper.spec_to_dict(spec))
                if not isinstance(payload, dict) or _normalize_payload(dict(payload)) != expected:
                    raise MutationError(f"cannot safely remove unverified server: {self.harness}", status=409)
        if occurrences > 1:
            raise MutationError(f"cannot safely remove duplicate server entries: {self.harness}", status=409)

    def disable_server(self, name: str) -> None:
        for config_path in self._discovery_config_paths:
            if not config_path.is_file():
                continue
            with file_lock(self._lock_path(config_path)):
                document = self._load_document(config_path)
                removed = False
                for subtree_path in self._read_subtree_paths:
                    self._guard_entry(self._read_subtree(document, subtree_path), name)
                    removed = self._remove_from_subtree(document, subtree_path, name) or removed
                if not removed:
                    continue
                atomic_write_text(config_path, self._dump_document(document), follow_symlinks=True)

    def _guard_entry(self, subtree: Mapping[str, object], name: str) -> None:
        """Let a mapper refuse to replace or remove an entry it cannot restore."""
        guard = getattr(self._mapper, "guard_overwrite", None)
        if guard is not None and name in subtree:
            guard(name, subtree[name])

    def _remove_from_noncanonical_config_paths(self, name: str) -> None:
        for config_path in self._discovery_config_paths:
            if config_path == self.config_path or not config_path.is_file():
                continue
            with file_lock(self._lock_path(config_path)):
                document = self._load_document(config_path)
                removed = False
                for subtree_path in self._read_subtree_paths:
                    removed = self._remove_from_subtree(document, subtree_path, name) or removed
                if removed:
                    atomic_write_text(config_path, self._dump_document(document), follow_symlinks=True)

    def _require_mcp_writable(self) -> None:
        status = self.status()
        if status.mcp_writable:
            return
        reason = status.mcp_unavailable_reason or f"{self.label} MCP config is not writable"
        raise MutationError(reason, status=400)

    def _mcp_write_capability(self, *, installed: bool) -> tuple[bool, str | None]:
        # No harness declares a capability_probe today — the only one that did was
        # OpenClaw, retired 2026-08-09. The mechanism is kept because it is part of the
        # ConfigSubtreeBindingProfile contract and the next harness whose MCP support is
        # version-dependent will need it; an unrecognised probe degrades to "writable iff
        # installed" rather than silently claiming support.
        if self._capability_probe is None:
            return True, None
        reason = self._capability_unavailable_reason or f"{self.label} MCP support is unavailable"
        return (installed, None if installed else reason)

    @staticmethod
    def _lock_path(config_path: Path) -> Path:
        return config_path.with_suffix(config_path.suffix + ".lock")

    def _is_installed(self) -> bool:
        return self._definition.is_installed(self._context)

    def _read_entries(self) -> tuple[_RawEntry, ...]:
        entries: list[_RawEntry] = []
        seen_names: set[str] = set()
        for config_path in self._discovery_config_paths:
            if not config_path.is_file():
                continue
            document = self._load_document(config_path)
            for subtree_path in self._read_subtree_paths:
                subtree = self._read_subtree(document, subtree_path)
                for name, value in subtree.items():
                    if name in seen_names or not isinstance(value, dict):
                        continue
                    seen_names.add(name)
                    entries.append(
                        _RawEntry(
                            name=name,
                            payload=dict(value),
                            config_path=config_path,
                            subtree_path=subtree_path,
                        )
                    )
        return tuple(entries)

    def invalidate(self) -> None:
        return None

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

    def _read_subtree(
        self,
        document: Mapping[str, object],
        subtree_path: SubtreePath,
    ) -> Mapping[str, object]:
        cursor: object = document
        for segment in subtree_path:
            if not isinstance(cursor, Mapping):
                return {}
            cursor = cursor.get(segment, {})
        if isinstance(cursor, Mapping):
            return cursor
        return {}

    def _ensure_subtree(
        self,
        document: MutableMapping[str, object],
        subtree_path: SubtreePath,
    ) -> MutableMapping[str, object]:
        cursor: MutableMapping[str, object] = document
        for segment in subtree_path:
            existing = cursor.get(segment)
            if not isinstance(existing, MutableMapping):
                existing = new_subtree(self._file_format)
                cursor[segment] = existing
            cursor = existing
        return cursor

    def _remove_from_subtree(
        self,
        document: dict[str, object],
        subtree_path: SubtreePath,
        name: str,
    ) -> bool:
        cursor: MutableMapping[str, object] = document
        for segment in subtree_path[:-1]:
            existing = cursor.get(segment)
            if not isinstance(existing, MutableMapping):
                return False
            cursor = existing
        leaf_key = subtree_path[-1]
        subtree = cursor.get(leaf_key)
        if not isinstance(subtree, MutableMapping) or name not in subtree:
            return False
        del subtree[name]
        if not subtree:
            cursor.pop(leaf_key, None)
        return True


def build_mcp_adapters(
    kernel: HarnessKernelService,
) -> tuple[FileBackedMcpAdapter, ...]:
    return tuple(
        FileBackedMcpAdapter(
            definition=binding.definition,
            profile=binding.profile,
            context=kernel.context,
        )
        for binding in kernel.bindings_for_family("mcp")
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
    if key == "enabled" and value is True:
        return True
    if key == "transport" and value == "stdio":
        return True
    if key in {"headers", "env", "environment", "http_headers"} and value in ({}, []):
        return True
    if key == "args" and value == []:
        return True
    if key == "sensitive" and value is False:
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


__all__ = ["FileBackedMcpAdapter", "build_mcp_adapters"]
