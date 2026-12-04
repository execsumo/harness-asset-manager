from __future__ import annotations

import json
import os
import secrets
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from threading import Lock
from typing import Literal, Protocol
from uuid import UUID

from harness_asset_manager.application.mutation_audit import MutationAuditJournal
from harness_asset_manager.config_document import JsoncDocument, load_config_document
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import PROJECT_CAPABILITIES, PreferenceKey
from harness_asset_manager.harness.contracts import ConfigSubtreeBindingProfile
from harness_asset_manager.harness.kernel import HarnessKernelService
from harness_asset_manager.hashing import hash_bytes

from .contracts import (
    FileProbe,
    GuardedPublisher,
    ObjectExpectation,
    Publication,
    probe_file,
)
from .registry import FileIdentity, ProjectRegistry, open_directory

_CAPABILITY = next(entry for entry in PROJECT_CAPABILITIES if (entry.harness, entry.family) == ("claude", "configs"))
_PROJECT_PATH = PurePosixPath(_CAPABILITY.path_template)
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
        return _read_settings(probe_file(root_fd, _PROJECT_PATH, max_bytes=_MAX_BYTES))


@dataclass
class StagedPreference:
    parent_fd: int
    target_name: str
    staging_fd: int
    staged_name: str
    staged: ObjectExpectation
    publication: Publication | None = None


class PreferenceStager(Protocol):
    def stage(
        self,
        *,
        destination: PreferenceLocator,
        root_fd: int,
        relative_path: PurePosixPath,
        parent_identity: FileIdentity | None,
        expected: ObjectExpectation | None,
        content: bytes,
    ) -> AbstractContextManager[StagedPreference]:
        """Hold the applicable project or User write lock and journal durable staging.

        Stage on the target filesystem and borrow root_fd for the context lifetime. Validate Git boundaries and
        portability, preserve the existing file mode, and verify descriptor
        reachability before and after publication. Leave the live path untouched
        during staging. For an absent settings parent, stage the parent directory
        with the candidate file inside it for exclusive directory publication.
        Use publication on exit to retain displaced or staged objects when needed
        and resolve the journal only when the outcome is known.
        """
        ...


@dataclass(frozen=True)
class _Stamp:
    root: FileIdentity
    parent: FileIdentity | None
    file: ObjectExpectation | None


@dataclass(frozen=True)
class _Endpoint:
    root_fd: int
    path: Path
    relative_path: PurePosixPath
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
        publisher: GuardedPublisher,
        stager: PreferenceStager,
        audit: MutationAuditJournal,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._registry = registry
        self._kernel = kernel
        self._publisher = publisher
        self._stager = stager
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
                # Validate the candidate size and span parser before issuing a token.
                _patch(target.probe, changes)

        with self._pending_lock:
            now = self._now()
            self._pending = {token: entry for token, entry in self._pending.items() if entry.expires_at > now}
            if len(self._pending) >= _MAX_PREVIEWS:
                self._pending.pop(next(iter(self._pending)))
            token = secrets.token_urlsafe(32)
            expires_at = now + _PREVIEW_LIFETIME
            self._pending[token] = _Pending(anchor, expires_at, source, destination, origin.stamp, target.stamp)
        return PreferencePreview(token, expires_at, destination, target.path, effect, changes)

    def apply(self, project_id: UUID, token: str) -> PreferenceApplyResult:
        pending: _Pending | None = None
        try:
            with self._pending_lock:
                entry = self._pending.get(token)
                if entry is None or entry.anchor != project_id or entry.expires_at <= self._now():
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
            publishing = False
            staged: StagedPreference | None = None
            try:
                with self._stager.stage(
                    destination=pending.destination, root_fd=target.root_fd, relative_path=target.relative_path,
                    parent_identity=target.stamp.parent, expected=target.stamp.file, content=content,
                ) as staged:
                    with self._open(pending.source) as current_source, self._open(pending.destination) as current_target:
                        if (current_source.stamp, current_target.stamp) != (source.stamp, target.stamp):
                            raise _stale()
                    publishing = True
                    staged.publication = self._publisher.publish(
                        parent_fd=staged.parent_fd, target_name=staged.target_name,
                        staging_fd=staged.staging_fd, staged_name=staged.staged_name,
                        staged=staged.staged, expected=target.stamp.file,
                    )
                    if staged.publication.outcome == "collision":
                        raise MutationError("The settings destination is occupied.", 409, code="collision")
                    if staged.publication.outcome == "conflict":
                        raise MutationError("Settings publication requires recovery.", 409, code="recovery_required")
            except MutationError as error:
                # Transaction components can report statuses but their diagnostics
                # may contain private paths or raw settings. Expose fixed messages.
                if staged and staged.publication and staged.publication.outcome == "published":
                    raise MutationError("Settings publication requires recovery.", 409, code="recovery_required") from None
                messages = {
                    "stale_preview": "Settings changed or the preview is unavailable.",
                    "collision": "The settings destination is occupied.",
                    "recovery_required": "Settings publication requires recovery.",
                }
                code = error.code if error.code in messages else None
                message = messages[code] if code else "Settings could not be safely published."
                raise MutationError(message, error.status, code=code) from None
            except Exception:
                if publishing:
                    raise MutationError("Settings publication requires recovery.", 409, code="recovery_required") from None
                raise MutationError("Settings could not be safely published.", 503) from None
            return PreferenceApplyResult(pending.destination, hash_bytes(content), changed=True)

    @contextmanager
    def _open(self, locator: PreferenceLocator) -> Iterator[_Endpoint]:
        with ExitStack() as stack:
            project_id = locator.project_id
            if project_id is None:
                binding = self._kernel.binding_for("claude", "configs")
                if not isinstance(binding, ConfigSubtreeBindingProfile):
                    raise MutationError("The Claude User settings binding is unavailable.", 422)
                home = self._kernel.context.home
                path = binding.resolve_config_path(self._kernel.context)
                try:
                    relative_path = PurePosixPath(path.relative_to(home))
                    if relative_path != _PROJECT_PATH:
                        raise ValueError
                    root_fd = stack.enter_context(open_directory(home))
                except (OSError, ValueError):
                    raise MutationError("The Claude User settings root is unavailable.", 422) from None
            else:
                relative_path = _PROJECT_PATH
                root_fd = stack.enter_context(self._registry.open_checkout(project_id, "claude", "configs"))
                path = self._registry.get(project_id).root / relative_path

            root = FileIdentity.from_stat(os.fstat(root_fd))
            parent = _parent_identity(root_fd, relative_path)
            try:
                probe = probe_file(root_fd, relative_path, max_bytes=_MAX_BYTES)
            except MutationError as error:
                if error.status == 409:
                    raise _stale() from None
                raise
            if parent != _parent_identity(root_fd, relative_path):
                raise _stale()
            stamp = _Stamp(root, parent, probe.stamp if probe else None)
            yield _Endpoint(root_fd, path, relative_path, stamp, probe)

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


def _validate_locator(locator: PreferenceLocator) -> None:
    if (
        locator.harness != "claude" or locator.family != "configs"
        or (locator.project_id is not None and not isinstance(locator.project_id, UUID))
    ):
        raise MutationError("Expected a Claude preferences endpoint.", 422)
    if (
        not isinstance(locator.keys, tuple) or not locator.keys
        or any(type(key) is not str or key not in _CAPABILITY.preference_keys for key in locator.keys)
        or len(set(locator.keys)) != len(locator.keys)
    ):
        raise MutationError("Expected distinct allowlisted preference keys.", 422)


def _parent_identity(root_fd: int, path: PurePosixPath) -> FileIdentity | None:
    try:
        entry = os.stat(path.parts[0], dir_fd=root_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError:
        raise MutationError("The settings directory could not be safely read.", 422) from None
    return FileIdentity.from_stat(entry)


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
    for key in _CAPABILITY.preference_keys:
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
