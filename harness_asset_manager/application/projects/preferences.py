from __future__ import annotations

import json
import os
import secrets
import stat
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Literal
from uuid import UUID

from harness_asset_manager.application.mutation_audit import MutationAuditJournal
from harness_asset_manager.config_document import JsoncDocument, load_config_document
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import PreferenceKey
from harness_asset_manager.harness.contracts import ConfigSubtreeBindingProfile
from harness_asset_manager.harness.kernel import HarnessKernelService
from harness_asset_manager.hashing import hash_bytes

from .contracts import FileProbe, ObjectExpectation, probe_file
from .preference_transactions import (
    CLAUDE_PREFERENCES,
    SETTINGS_PATH,
    PreferenceTarget,
    PreferenceTransactions,
)
from .registry import FileIdentity, ProjectRegistry, open_directory

_MAX_BYTES = 1024 * 1024
_PREVIEW_LIFETIME = timedelta(minutes=5)
_MAX_PREVIEWS = 256

PreferenceEffect = Literal["create", "patch", "no_change"]


@dataclass(frozen=True)
class PreferenceLocator:
    """A None project_id selects the User binding."""

    project_id: UUID | None
    keys: tuple[PreferenceKey, ...]
    harness: Literal["claude"] = "claude"
    family: Literal["configs"] = "configs"


@dataclass(frozen=True)
class PreferenceChange:
    key: PreferenceKey
    before: bool | None
    after: bool


@dataclass(frozen=True)
class PreferencePreview:
    token: str = field(repr=False)
    expires_at: datetime
    destination: PreferenceLocator
    destination_path: Path
    effect: PreferenceEffect
    changes: tuple[PreferenceChange, ...]


@dataclass(frozen=True)
class PreferenceApplyResult:
    destination: PreferenceLocator
    resulting_digest: str
    changed: bool


def read_project_preferences(registry: ProjectRegistry, project_id: UUID) -> dict[PreferenceKey, bool]:
    with registry.open_checkout(project_id, "claude", "configs") as root_fd:
        return _read_settings(probe_file(root_fd, SETTINGS_PATH, max_bytes=_MAX_BYTES))


@dataclass(frozen=True)
class _Stamp:
    root: FileIdentity
    parent: FileIdentity | None
    file: ObjectExpectation | None
    mode: int | None
    location_revision: int | None


@dataclass(frozen=True)
class _Endpoint:
    path: Path
    root: Path
    stamp: _Stamp
    probe: FileProbe | None = field(repr=False)


@dataclass(frozen=True)
class _Pending:
    anchor: UUID
    expires_at: datetime
    source: PreferenceLocator
    destination: PreferenceLocator
    source_stamp: _Stamp
    destination_stamp: _Stamp


class ProjectPreferencesService:
    """Claude settings copies with process-local, expiring preview tokens."""

    def __init__(
        self,
        registry: ProjectRegistry,
        kernel: HarnessKernelService,
        *,
        transactions: PreferenceTransactions,
        audit: MutationAuditJournal,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._registry = registry
        self._kernel = kernel
        self._transactions = transactions
        self._audit = audit
        self._now = now
        self._pending: dict[str, _Pending] = {}
        self._pending_lock = Lock()

    def read(self, locator: PreferenceLocator) -> dict[PreferenceKey, bool]:
        _validate_locator(locator)
        with self._open(locator) as endpoint:
            values = _read_settings(endpoint.probe)
        return {key: values[key] for key in locator.keys if key in values}

    def preview(
        self, project_id: UUID, source: PreferenceLocator, destination: PreferenceLocator,
    ) -> PreferencePreview:
        _validate_locator(source)
        _validate_locator(destination)
        anchor = destination.project_id or source.project_id
        if anchor is None or project_id != anchor or source.project_id == destination.project_id:
            raise MutationError("Expected distinct scopes with a matching route project.", 422)
        if set(source.keys) != set(destination.keys):
            raise MutationError("Select the same preference keys at both endpoints.", 422)

        with self._open(source) as origin, self._open(destination) as target:
            changes = _changes(origin.probe, target.probe, destination.keys)
            if origin.stamp.root == target.stamp.root:
                raise MutationError("Preference scopes refer to the same settings location.", 422)
            effect: PreferenceEffect = "no_change"
            if changes:
                effect = "create" if target.probe is None else "patch"
                content = _patch(target.probe, changes)
                try:
                    self._transactions.verify_candidate(_publication_target(destination, target), content)
                except MutationError as error:
                    raise MutationError(
                        "The proposed settings cannot be safely written to this project.",
                        error.status, code=error.code if error.code == "git_not_portable" else None,
                    ) from None

        with self._pending_lock:
            now = self._now()
            self._pending = {token: entry for token, entry in self._pending.items() if entry.expires_at > now}
            if len(self._pending) >= _MAX_PREVIEWS:
                self._pending.pop(next(iter(self._pending)))
            token = secrets.token_urlsafe(32)
            expires_at = now + _PREVIEW_LIFETIME
            self._pending[token] = _Pending(anchor, expires_at, source, destination, origin.stamp, target.stamp)
        return PreferencePreview(token, expires_at, destination, target.path, effect, changes)

    def apply(
        self, project_id: UUID, token: str, *,
        endpoints: tuple[PreferenceLocator, PreferenceLocator] | None = None,
    ) -> PreferenceApplyResult:
        pending: _Pending | None = None
        try:
            with self._pending_lock:
                entry = self._pending.get(token)
                if (
                    entry is None or entry.anchor != project_id or entry.expires_at <= self._now()
                    or (endpoints is not None and endpoints != (entry.source, entry.destination))
                ):
                    raise _stale()
                pending = self._pending.pop(token)
            result = self._apply(pending)
        except MutationError as error:
            self._record(pending, "failed", type(error).__name__)
            raise
        self._record(pending, "succeeded" if result.changed else "no_change")
        return result

    def _apply(self, pending: _Pending) -> PreferenceApplyResult:
        with self._open(pending.source) as source, self._open(pending.destination) as target:
            if (source.stamp, target.stamp) != (pending.source_stamp, pending.destination_stamp):
                raise _stale()
            changes = _changes(source.probe, target.probe, pending.destination.keys)
            if not changes:
                assert target.stamp.file is not None
                return PreferenceApplyResult(pending.destination, target.stamp.file.digest, changed=False)

            content = _patch(target.probe, changes)

            def revalidate() -> None:
                # Reopen both endpoints after staging and the Git policy check.
                with self._open(pending.destination) as current_target, self._open(pending.source) as current_source:
                    if (
                        self._now() >= pending.expires_at
                        or (current_source.stamp, current_target.stamp) != (source.stamp, target.stamp)
                    ):
                        raise _stale()

            try:
                self._transactions.apply(
                    _publication_target(pending.destination, target),
                    content,
                    revalidate=revalidate,
                )
            except MutationError as error:
                # Transaction components can report statuses but their diagnostics
                # may contain private paths or raw settings. Expose fixed messages.
                messages = {
                    "stale_preview": "Settings changed or the preview is unavailable.",
                    "collision": "The settings destination is occupied.",
                    "recovery_required": "Settings publication requires recovery.",
                    "git_not_portable": "The proposed settings cannot be safely written to this project.",
                }
                code = error.code if error.code in messages else None
                message = messages[code] if code else "Settings could not be safely published."
                raise MutationError(message, error.status, code=code) from None
            except Exception:
                raise MutationError("Settings could not be safely published.", 503) from None
            return PreferenceApplyResult(pending.destination, hash_bytes(content), changed=True)

    @contextmanager
    def _open(self, locator: PreferenceLocator) -> Iterator[_Endpoint]:
        with ExitStack() as stack:
            project_id = locator.project_id
            location_revision = None
            if project_id is None:
                binding = self._kernel.binding_for("claude", "configs")
                if not isinstance(binding, ConfigSubtreeBindingProfile):
                    raise MutationError("The Claude User settings binding is unavailable.", 422)
                root_path = self._kernel.context.home
                path = binding.resolve_config_path(self._kernel.context)
                try:
                    if PurePosixPath(path.relative_to(root_path)) != SETTINGS_PATH:
                        raise ValueError
                    root_fd = stack.enter_context(open_directory(root_path))
                except (OSError, ValueError):
                    raise MutationError("The Claude User settings root is unavailable.", 422) from None
            else:
                project = self._registry.get(project_id)
                root_fd = stack.enter_context(self._registry.open_checkout(project_id, "claude", "configs"))
                if self._registry.get(project_id) != project:
                    raise _stale()
                root_path = project.root
                location_revision = project.location_revision
                path = root_path / SETTINGS_PATH

            root = FileIdentity.from_stat(os.fstat(root_fd))
            try:
                parent, probe, mode = _probe_settings(root_fd, stack)
            except MutationError as error:
                if error.status == 409:
                    raise _stale() from None
                raise
            stamp = _Stamp(root, parent, probe.stamp if probe else None, mode, location_revision)
            yield _Endpoint(path, root_path, stamp, probe)

    def _record(self, pending: _Pending | None, outcome: str, error_type: str | None = None) -> None:
        parameters: dict[str, object] = {"harness": "claude"}
        if pending is not None:
            parameters.update(
                project_id=str(pending.anchor),
                source_scope="user" if pending.source.project_id is None else "project",
                destination_scope="user" if pending.destination.project_id is None else "project",
                keys=list(pending.destination.keys),
            )
        try:
            self._audit.append(
                family="configs", operation="copy_preferences", parameters=parameters,
                target_paths=(), outcome=outcome, error_type=error_type,
            )
        except OSError:
            # Reporting a committed change as failed can prompt an unsafe retry.
            return


def _publication_target(locator: PreferenceLocator, endpoint: _Endpoint) -> PreferenceTarget:
    stamp = endpoint.stamp
    return PreferenceTarget(locator.project_id, endpoint.root, stamp.root, stamp.parent, stamp.file, stamp.mode)


def _validate_locator(locator: PreferenceLocator) -> None:
    if (
        locator.harness != "claude" or locator.family != "configs"
        or (locator.project_id is not None and not isinstance(locator.project_id, UUID))
    ):
        raise MutationError("Expected a Claude preferences endpoint.", 422)
    if (
        not isinstance(locator.keys, tuple) or not locator.keys
        or any(type(key) is not str or key not in CLAUDE_PREFERENCES.preference_keys for key in locator.keys)
        or len(set(locator.keys)) != len(locator.keys)
    ):
        raise MutationError("Expected distinct allowlisted preference keys.", 422)


def _entry(fd: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _probe_settings(
    root_fd: int, stack: ExitStack,
) -> tuple[FileIdentity | None, FileProbe | None, int | None]:
    """Bind the mode to the same file observation as the byte digest."""
    parent_name = SETTINGS_PATH.parent.name
    filename = SETTINGS_PATH.name
    try:
        parent = _entry(root_fd, parent_name)
        if parent is None:
            return None, None, None
        identity = FileIdentity.from_stat(parent)
        parent_fd = os.open(parent_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
        stack.callback(os.close, parent_fd)
        if FileIdentity.from_stat(os.fstat(parent_fd)) != identity:
            raise _stale()
        before = _entry(parent_fd, filename)
        probe = probe_file(root_fd, SETTINGS_PATH, max_bytes=_MAX_BYTES)
        after = _entry(parent_fd, filename)
        reachable = _entry(root_fd, parent_name)
    except FileNotFoundError:
        raise _stale() from None
    except OSError:
        raise MutationError("The settings path could not be safely read.", 422) from None
    if reachable is None or FileIdentity.from_stat(reachable) != identity:
        raise _stale()
    if before is None and after is None and probe is None:
        return identity, None, None
    if (
        before is None or after is None or probe is None
        or FileIdentity.from_stat(before) != probe.stamp.identity
        or FileIdentity.from_stat(after) != probe.stamp.identity
        or (before.st_mode, before.st_ctime_ns) != (after.st_mode, after.st_ctime_ns)
    ):
        raise _stale()
    return identity, probe, stat.S_IMODE(after.st_mode)


def _stale() -> MutationError:
    return MutationError("Settings changed or the preview is unavailable.", 409, code="stale_preview")


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _reject_constant(_: str) -> object:
    raise ValueError


def _read_settings(probe: FileProbe | None) -> dict[PreferenceKey, bool]:
    if probe is None:
        return {}
    try:
        text = probe.content.decode("utf-8")
        value = json.loads(text, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise MutationError("Settings must be valid UTF-8 JSON with unique keys.", 422) from None
    if not isinstance(value, dict):
        raise MutationError("Settings must contain a JSON object.", 422)
    values: dict[PreferenceKey, bool] = {}
    for key in CLAUDE_PREFERENCES.preference_keys:
        if key in value:
            item = value[key]
            if type(item) is not bool:
                raise MutationError("Allowlisted preferences must contain Boolean values.", 422)
            values[key] = item
    return values


def _changes(
    source: FileProbe | None, destination: FileProbe | None, keys: tuple[PreferenceKey, ...],
) -> tuple[PreferenceChange, ...]:
    if source is None:
        raise MutationError("The source settings file is missing.", 422)
    origin = _read_settings(source)
    target = _read_settings(destination)
    if any(key not in origin for key in keys):
        raise MutationError("A selected preference is missing at the source.", 422)
    return tuple(
        PreferenceChange(key, target.get(key), origin[key])
        for key in sorted(keys)
        if target.get(key) != origin[key]
    )


def _patch(probe: FileProbe | None, changes: tuple[PreferenceChange, ...]) -> bytes:
    # _changes has already strictly validated the immutable probe.
    text = probe.content.decode("utf-8") if probe is not None else "{}\n"
    try:
        document = load_config_document(text, file_format="json")
    except (ValueError, RecursionError):
        raise MutationError("Settings exceed the parser limits.", 422) from None
    assert isinstance(document, JsoncDocument) and document._shape is not None
    shape = document._shape
    members = {member.key: member.value for member in shape.members}
    edits: list[tuple[int, int, str]] = []
    additions: list[str] = []
    for change in changes:
        value = json.dumps(change.after)
        span = members.get(change.key)
        if span is None:
            additions.append(f"{json.dumps(change.key)}: {value}")
        else:
            edits.append((span.start, span.end, value))
    if additions:
        end = shape.members[-1].value.end if shape.members else shape.start + 1
        prefix = ", " if shape.members else ""
        edits.append((end, end, prefix + ", ".join(additions)))
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    content = text.encode("utf-8")
    if len(content) > _MAX_BYTES:
        raise MutationError("Patched settings exceed the size limit.", 422)
    return content
