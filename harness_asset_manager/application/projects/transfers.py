"""Explicit snapshot selection and guarded publication into registered checkouts."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tomllib
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from threading import Lock
from time import monotonic
from typing import Literal, Protocol, TypeVar
from uuid import UUID, uuid4

from pydantic import TypeAdapter

from harness_asset_manager.application.agents.store import AgentStore
from harness_asset_manager.application.mutation_audit import MutationAuditJournal
from harness_asset_manager.application.skills.store import SkillStore
from harness_asset_manager.application.slash_commands.codecs import render_slash_command
from harness_asset_manager.application.slash_commands.models import SlashCommand
from harness_asset_manager.application.slash_commands.store import (
    SlashCommandStore,
    validate_command,
)
from harness_asset_manager.atomic_files import atomic_write_text, file_lock
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import ProjectFamily, ProjectHarness

from .contracts import SINGLE_FILE_NAME, ObjectExpectation, RevisionFile
from .discovery import (
    _MAX_DEPTH,
    _MAX_FILE_BYTES,
    _MAX_PACKAGE_BYTES,
    _MAX_PACKAGE_ENTRIES,
    AssetFamily,
    ProjectAssetLocator,
    _fold,
    _inspect_markdown,
    _InventoryLimit,
    _names,
    _open_child,
    _read_file,
    _read_gitlinks,
    _read_package,
    _ScanBudget,
    _stamp,
    _verify_checkout_root,
)
from .filesystem import Write
from .git_portability import GitCandidate, git_portability_fingerprint
from .lockfile import (
    LOCKFILE_NAME,
    InstallPin,
    LockfileError,
    decode_lockfile,
    encode_lockfile,
    project_asset_path,
)
from .publication_storage import PublicationStorage
from .registry import FileIdentity, Project, ProjectRegistry, open_directory
from .revisions import RevisionStore, RevisionStoreError, snapshot_digest
from .transfer_diff import text_file_diff

_LOCK_PATH = PurePosixPath(LOCKFILE_NAME)
_MAX_LOCK = 1024 * 1024
_MAX_MARKDOWN = 256 * 1024
_TOKEN_LIMIT = 128
TRANSFER_TOKEN_TTL_SECONDS = 300
_T = TypeVar("_T")


@dataclass(frozen=True)
class UserAsset:
    family: AssetFamily
    slug: str


Source = ProjectAssetLocator | UserAsset


class OriginBindings(Protocol):
    """Machine-local origin mapping. Compare-and-set must serialize across writers."""

    def get(self, source_id: UUID) -> Source | None: ...

    def mapped_ids(self, source_ids: set[UUID]) -> set[UUID]: ...

    def assign(self, source: Source) -> UUID:
        """Reuse the origin assigned to this locator, or durably assign a new UUID."""
        ...

    def bind(self, source_id: UUID, expected: Source | None, candidate: Source) -> bool:
        """Replace only the reviewed mapping. Refuse a candidate assigned to another origin."""
        ...


@dataclass(frozen=True)
class _OriginState:
    version: Literal[1]
    origins: dict[UUID, Source]


_ORIGIN_STATE = TypeAdapter(_OriginState)


class LocalOriginBindings:
    """Persist trusted source locators in a private, machine-local directory.

    Pass an app-owned state directory outside the shared library and any
    registered checkout. Reads never create the directory, file or lock.
    """

    def __init__(self, state_dir: Path) -> None:
        self._path = state_dir / "project-origins.json"
        self._lock = state_dir / "project-origins.lock"

    def get(self, source_id: UUID) -> Source | None:
        return self._load().get(source_id)

    def mapped_ids(self, source_ids: set[UUID]) -> set[UUID]:
        return source_ids.intersection(self._load())

    def assign(self, source: Source) -> UUID:
        _source_path(source)
        with self._edit() as entries:
            for key, existing in entries.items():
                if existing == source:
                    return key
            key = uuid4()
            entries[key] = source
            self._save(entries)
            return key

    def bind(self, source_id: UUID, expected: Source | None, candidate: Source) -> bool:
        _source_path(candidate)
        with self._edit() as entries:
            if entries.get(source_id) != expected or any(
                key != source_id and source == candidate for key, source in entries.items()
            ):
                return False
            if expected != candidate:
                entries[source_id] = candidate
                self._save(entries)
            return True

    def _check_storage(self) -> None:
        if self._path.parent.resolve() != self._path.parent:
            raise ValueError
        for path in (self._path, self._lock):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError

    def _load(self) -> dict[UUID, Source]:
        try:
            self._check_storage()
            with self._path.open("rb") as handle:
                raw = handle.read(_MAX_LOCK + 1)
            if len(raw) > _MAX_LOCK:
                raise ValueError
            payload = json.loads(raw, object_pairs_hook=_unique_object)
            if (
                not isinstance(payload, dict) or payload.keys() != {"version", "origins"}
                or type(payload["version"]) is not int or not isinstance(payload["origins"], dict)
            ):
                raise ValueError
            for row in payload["origins"].values():
                if not isinstance(row, dict) or row.keys() not in (
                    {"family", "slug"}, {"project_id", "harness", "family", "slug"},
                ):
                    raise ValueError
                if "project_id" in row:
                    # Refuse invalid project records before decoding the union.
                    _asset_path(ProjectAssetLocator(UUID(row["project_id"]), row["harness"], row["family"], row["slug"]))
            entries = _ORIGIN_STATE.validate_json(raw, strict=True).origins
            if len(set(entries.values())) != len(entries):
                raise ValueError
            for source in entries.values():
                _source_path(source)
            return entries
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, RuntimeError, TypeError, AttributeError, MutationError):
            raise MutationError("Machine-local origin bindings are unavailable or invalid.", 503) from None

    @contextmanager
    def _edit(self) -> Iterator[dict[UUID, Source]]:
        try:
            self._check_storage()
            with file_lock(self._lock):
                yield self._load()
        except (OSError, ValueError, RuntimeError):
            raise MutationError("Could not update machine-local origin bindings.", 503) from None

    def _save(self, entries: dict[UUID, Source]) -> None:
        data = _ORIGIN_STATE.dump_json(_OriginState(1, entries))
        if len(data) > _MAX_LOCK:
            raise ValueError
        atomic_write_text(self._path, data.decode("utf-8") + "\n")
        with open_directory(self._path.parent) as fd:
            os.fsync(fd)


class ProjectPublication(Protocol):
    """Project-specific recovery handle using a private same-device journal."""

    def pending(self) -> tuple[UUID, ...]: ...

    def apply(
        self, writes: tuple[Write, ...], *, before_publish: Callable[[PurePosixPath], None],
        purpose: Literal["asset_transfer"],
    ) -> UUID:
        """Run the guard under the checkout lock after intent, before each rename.

        A guard refusal retains any durable intent. Recovery must recognize
        this purpose and cannot finish a guarded write through generic replay.
        """
        ...


class GitValidation(Protocol):
    def __call__(
        self, project: Project, asset_path: PurePosixPath, files: tuple[tuple[PurePosixPath, bytes, bool], ...],
    ) -> str:
        """Validate proposed files and the whole asset tree for Git boundaries.

        Return a fingerprint binding relevant Git config, attributes, index and
        HEAD (including branch identity). Include the supplied lockfile even for
        resync. Never execute repository code or change Git state.
        """
        ...


@dataclass(frozen=True)
class _CheckoutPublication:
    storage: PublicationStorage
    project: Project

    def pending(self) -> tuple[UUID, ...]:
        return self.storage.pending(self.project.id, self.project.root, self.project.identity.root)

    def apply(
        self, writes: tuple[Write, ...], *, before_publish: Callable[[PurePosixPath], None],
        purpose: Literal["asset_transfer"],
    ) -> UUID:
        project = self.project
        return self.storage.journal_for(project.id, project.root, project.identity.root).apply(
            writes, before_publish=before_publish, purpose=purpose,
        )


def _validate_project_git(
    project: Project, asset_path: PurePosixPath, files: tuple[tuple[PurePosixPath, bytes, bool], ...],
) -> str:
    _verify_checkout_root(project)
    fingerprint = git_portability_fingerprint(project.root, asset_path, (GitCandidate(*file) for file in files))
    _verify_checkout_root(project)
    return fingerprint


class CanonicalUserSources:
    """Read the canonical stores directly without inventory, adoption or enabling."""

    def __init__(
        self, skills: SkillStore, agents: AgentStore, commands: SlashCommandStore, *, data_directory: Path | None = None,
    ) -> None:
        self._skills = skills
        self._agents = agents
        self._commands = commands
        self._data_directory = data_directory
        self._canonical_data_directory = data_directory.resolve() if data_directory is not None else None

    def _directory(self, family: AssetFamily) -> Path:
        path = {
            "skills": self._skills.root,
            "agents": self._agents.agents_root,
            "slash_commands": self._commands.paths.commands_dir,
        }[family]
        if self._data_directory is not None and self._canonical_data_directory is not None:
            return self._canonical_data_directory / path.relative_to(self._data_directory)
        return path

    @staticmethod
    def _suffix(family: AssetFamily) -> str:
        return {"skills": "", "agents": ".md", "slash_commands": ".toml"}[family]

    def list(self, harness: ProjectHarness, family: AssetFamily) -> tuple[UserAsset, ...]:
        """Return exact eligible locators under one canonical store directory."""
        budget = _ScanBudget()
        eligible: list[UserAsset] = []
        suffix = self._suffix(family)
        try:
            with open_directory(self._directory(family)) as parent:
                names = _names(parent, 4096, budget)
                folded = {key for name in names if (key := _fold(name)) != name}
                for name in names:
                    if not name.endswith(suffix) or _fold(name) in folded:
                        continue
                    source = UserAsset(family, name.removesuffix(suffix))
                    try:
                        _user_slug(source)
                        files = self._read_at(parent, name, family, budget)
                        _validate_user_source(source, files, harness)
                    except _InventoryLimit:
                        raise
                    except (MutationError, OSError, ValueError):
                        continue
                    eligible.append(source)
        except FileNotFoundError:
            return ()
        except (OSError, ValueError):
            raise MutationError("The canonical source directory could not be safely read.", 422) from None
        return tuple(eligible)

    def read(self, source: UserAsset) -> tuple[RevisionFile, ...] | None:
        _user_slug(source)
        name = source.slug + self._suffix(source.family)
        try:
            with open_directory(self._directory(source.family)) as parent:
                budget = _ScanBudget()
                return self._read_at(parent, name, source.family, budget) if _alias(parent, name, budget) else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise MutationError("The canonical source could not be safely read.", 422) from None

    @staticmethod
    def _read_at(parent: int, name: str, family: AssetFamily, budget: _ScanBudget) -> tuple[RevisionFile, ...]:
        if family == "skills":
            return tuple(_read_package(parent, name, os.fstat(parent).st_dev, budget))
        return (_read_file(parent, name, SINGLE_FILE_NAME, _MAX_MARKDOWN, budget),)


UserSourceReader = Callable[[UserAsset], tuple[RevisionFile, ...] | None]
UserSourceLister = Callable[[ProjectHarness, AssetFamily], tuple[UserAsset, ...]]


def build_project_transfers(
    registry: ProjectRegistry, data_directory: Path, local_directory: Path,
    sources: CanonicalUserSources, audit: MutationAuditJournal,
) -> ProjectTransfers:
    storage = PublicationStorage(local_directory)
    return ProjectTransfers(
        registry, RevisionStore(data_directory), LocalOriginBindings(local_directory), sources.read,
        _validate_project_git, lambda project: _CheckoutPublication(storage, project),
        audit=audit, list_user=sources.list,
    )


@dataclass(frozen=True)
class Rendition:
    version: str
    files: tuple[RevisionFile, ...]


def render_project(source: Source, destination: ProjectAssetLocator, files: tuple[RevisionFile, ...]) -> Rendition:
    if not isinstance(source, UserAsset) or source.family != "slash_commands":
        return Rendition("project-exact-v1", files)

    try:
        payload = tomllib.loads(files[0].content.decode("utf-8"))
        # Canonical command data is TOML. Render through the same codec as the
        # Claude User binding, without invoking its live binding writer.
        name, description, prompt = (payload.get(key) for key in ("name", "description", "prompt"))
        frontmatter = payload.get("frontmatter", [])
        if (
            len(files) != 1 or files[0].name != SINGLE_FILE_NAME
            or not isinstance(name, str) or name != source.slug
            or not isinstance(description, str) or not isinstance(prompt, str)
            or not isinstance(frontmatter, list) or not all(isinstance(line, str) for line in frontmatter)
        ):
            raise ValueError
        command = SlashCommand(name, description, prompt, tuple(frontmatter))
        validate_command(command)
        content = render_slash_command(command, "frontmatter_markdown").encode("utf-8")
    except (MutationError, ValueError, IndexError):
        raise MutationError("The canonical slash command is invalid.", 422) from None
    return Rendition("claude-command-markdown-v1", (RevisionFile(SINGLE_FILE_NAME, content, False),))


@dataclass(frozen=True)
class RevisionSelection:
    token: UUID
    source_id: UUID
    revision: str


@dataclass(frozen=True)
class FileVersion:
    digest: str
    size: int
    executable: bool


@dataclass(frozen=True)
class FileChange:
    path: PurePosixPath
    before: FileVersion | None
    after: FileVersion | None
    text_diff: str | None = field(default=None, repr=False)


TransferEffect = Literal["install", "update", "resync", "link_existing", "collision", "no_change"]


@dataclass(frozen=True)
class TransferPreview:
    token: UUID | None
    expires_at_monotonic: float | None
    destination: ProjectAssetLocator
    path: PurePosixPath
    effect: TransferEffect
    pin: InstallPin
    renderer: str
    changes: tuple[FileChange, ...]
    local_changes: tuple[FileChange, ...] | None
    replaces_existing: bool


@dataclass(frozen=True)
class TransferResult:
    destination: ProjectAssetLocator
    pin: InstallPin
    transaction_id: UUID | None


@dataclass(frozen=True)
class UpdateCheck:
    local_status: Literal["pinned", "modified", "missing"]
    source_status: Literal["unmapped", "unavailable", "current", "update_available"]
    selection: RevisionSelection | None = None


@dataclass(frozen=True)
class ReconnectPreview:
    token: UUID
    destination: ProjectAssetLocator
    candidate: Source
    source_id: UUID
    verified_revision: str


@dataclass(frozen=True)
class _Asset:
    files: tuple[RevisionFile, ...]
    stamp: ObjectExpectation
    mode: int


@dataclass(frozen=True)
class _Target:
    project: Project
    path: PurePosixPath
    parent: FileIdentity
    first_missing: PurePosixPath | None
    asset: _Asset | None
    lockfile: _Asset | None
    pins: tuple[InstallPin, ...]

    @property
    def state(self) -> _TargetState:
        return _TargetState(
            self.project, self.parent, self.first_missing,
            (self.asset.stamp, self.asset.mode) if self.asset else None,
            (self.lockfile.stamp, self.lockfile.mode) if self.lockfile else None,
        )

    @property
    def pin(self) -> InstallPin | None:
        return next((pin for pin in self.pins if pin.relative_path == self.path), None)


@dataclass(frozen=True)
class _TargetState:
    project: Project
    parent: FileIdentity
    first_missing: PurePosixPath | None
    asset: tuple[ObjectExpectation, int] | None
    lockfile: tuple[ObjectExpectation, int] | None


@dataclass(frozen=True)
class _Selection:
    summary: RevisionSelection
    source: Source
    # Managed copies prove a source revision through their portable pin and
    # matching installed bytes, even without a local source object.
    managed: InstallPin | None
    observed_digest: str
    observed_pin: InstallPin | None
    source_project: Project | None
    attachment: Source | None
    # The request locator includes a harness, while the canonical origin is shared.
    user_harness: ProjectHarness | None
    anchor: Project | None


@dataclass(frozen=True)
class _Transfer:
    destination: ProjectAssetLocator
    effect: TransferEffect
    pin: InstallPin
    replaces_existing: bool
    before: _TargetState
    git_stamp: str
    selection: _Selection | None


@dataclass(frozen=True)
class _Reconnect:
    preview: ReconnectPreview
    before: _TargetState
    previous: Source | None
    candidate_project: Project | None


def _hash(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _stale() -> MutationError:
    return MutationError("The asset or checkout changed, or the preview expired.", 409, code="stale_preview")


def _unavailable() -> MutationError:
    return MutationError("The verified source or rendition is unavailable.", 409, code="source_unavailable")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate origin binding key.")
    return result


def _source_path(source: Source) -> None:
    if isinstance(source, UserAsset):
        _user_slug(source)
    else:
        _asset_path(source)


def _user_slug(locator: UserAsset) -> None:
    _asset_path(ProjectAssetLocator(UUID(int=0), "claude", locator.family, locator.slug))


def _asset_path(locator: ProjectAssetLocator) -> PurePosixPath:
    if not isinstance(locator, ProjectAssetLocator) or not isinstance(locator.project_id, UUID):
        raise MutationError("A registered project asset destination is required.", 422)
    try:
        return project_asset_path(locator.harness, locator.family, locator.slug)
    except LockfileError as error:
        raise MutationError(str(error), 422) from None


def _files_digest(files: tuple[RevisionFile, ...]) -> str:
    if len(files) > _MAX_PACKAGE_ENTRIES or sum(len(file.content) for file in files) > _MAX_PACKAGE_BYTES:
        raise MutationError("The snapshot exceeds the revision size limit.", 422)
    try:
        return snapshot_digest(files)
    except ValueError:
        raise MutationError("The asset contains invalid or ambiguous revision files.", 422) from None


def _validate_rendition(target: ProjectAssetLocator, files: tuple[RevisionFile, ...]) -> None:
    if target.family == "skills":
        paths: set[tuple[str, ...]] = set()
        for file in files:
            parts = tuple(file.name.split("/"))
            if len(parts) > _MAX_DEPTH + 1 or len(file.content) > _MAX_FILE_BYTES:
                raise MutationError("The rendition exceeds project package limits.", 422)
            paths.update(parts[:depth] for depth in range(1, len(parts) + 1))
        if len(paths) > _MAX_PACKAGE_ENTRIES:
            raise MutationError("The rendition exceeds project package limits.", 422)
        markdown = next((file.content for file in files if file.name == "SKILL.md"), None)
    else:
        markdown = files[0].content if len(files) == 1 and files[0].name == SINGLE_FILE_NAME else None
    if markdown is None or len(markdown) > _MAX_MARKDOWN:
        raise MutationError("The rendition requires a valid asset Markdown document.", 422)
    _inspect_markdown(markdown, target.harness, target.family)


def _validate_user_source(source: UserAsset, files: tuple[RevisionFile, ...], harness: ProjectHarness) -> None:
    target = ProjectAssetLocator(UUID(int=0), harness, source.family, source.slug)
    _asset_path(target)
    _files_digest(files)
    _validate_rendition(target, render_project(source, target, files).files)


def _read_asset(parent: int, name: str, *, package: bool, limit: int) -> _Asset | None:
    try:
        before = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None
    budget = _ScanBudget()
    if package:
        files = tuple(sorted(
            _read_package(parent, name, os.fstat(parent).st_dev, budget), key=lambda file: file.name,
        ))
        digest = _files_digest(files)
    else:
        file = _read_file(parent, name, SINGLE_FILE_NAME, limit, budget)
        files = (file,)
        digest = _hash(file.content)
    if _stamp(before) != _stamp(os.stat(name, dir_fd=parent, follow_symlinks=False)):
        raise _stale()
    return _Asset(files, ObjectExpectation(FileIdentity.from_stat(before), digest), stat.S_IMODE(before.st_mode))


def _alias(fd: int, leaf: str, budget: _ScanBudget) -> bool:
    aliases = [name for name in _names(fd, 4096, budget) if _fold(name) == _fold(leaf)]
    if aliases and aliases != [leaf]:
        raise MutationError("The asset path has an ambiguous or noncanonical name.", 422)
    return bool(aliases)


def _physical_files(path: PurePosixPath, files: tuple[RevisionFile, ...], package: bool) -> dict[PurePosixPath, RevisionFile]:
    return {path / file.name if package else path: file for file in files}


def _diff(
    path: PurePosixPath, before: tuple[RevisionFile, ...], after: tuple[RevisionFile, ...], *,
    package: bool, include_text: bool = False,
) -> tuple[FileChange, ...]:
    left, right = _physical_files(path, before, package), _physical_files(path, after, package)

    def version(file: RevisionFile | None) -> FileVersion | None:
        return FileVersion(_hash(file.content), len(file.content), file.executable) if file else None

    changes = []
    remaining = 32 * 1024 if include_text else 0
    for name in sorted(left.keys() | right.keys()):
        old, new = left.get(name), right.get(name)
        if old == new:
            continue
        snippet = text_file_diff(name, old.content, new.content, remaining) if remaining and old and new else None
        if snippet:
            remaining -= len(snippet.encode("utf-8"))
        changes.append(FileChange(name, version(old), version(new), snippet))
    return tuple(changes)


class ProjectTransfers:
    def __init__(
        self,
        registry: ProjectRegistry,
        revisions: RevisionStore,
        origins: OriginBindings,
        read_user: UserSourceReader,
        validate_git: GitValidation,
        publication: Callable[[Project], ProjectPublication],
        *,
        render: Callable[[Source, ProjectAssetLocator, tuple[RevisionFile, ...]], Rendition] = render_project,
        now: Callable[[], float] = monotonic,
        audit: MutationAuditJournal | None = None,
        list_user: UserSourceLister | None = None,
    ) -> None:
        self._registry = registry
        self._revisions = revisions
        self._origins = origins
        self._read_user = read_user
        self._list_user = list_user
        self._validate_git = validate_git
        self._publication = publication
        self._render = render
        self._now = now
        self._audit = audit
        self._mutex = Lock()
        self._selections: dict[UUID, tuple[float, _Selection]] = {}
        self._previews: dict[UUID, tuple[float, _Transfer | _Reconnect]] = {}

    def clear_reviews(self) -> None:
        """Discard captured selections and previews when project asset changes are turned off."""
        with self._mutex:
            self._selections.clear()
            self._previews.clear()

    def list_user_sources(self, project_id: UUID, harness: ProjectHarness, family: AssetFamily) -> tuple[UserAsset, ...]:
        if self._list_user is None:
            raise MutationError("User transfer sources are unavailable.", 503)
        with self._registry.open_checkout(project_id, harness, family):
            return self._list_user(harness, family)

    def observe_origin_mappings(self, source_ids: Iterable[UUID]) -> dict[UUID, bool | None]:
        """Read local mappings once, without opening origins or checking their freshness."""
        ids = set(source_ids)
        if not ids:
            return {}
        try:
            mapped = self._origins.mapped_ids(ids)
        except MutationError:
            return dict.fromkeys(ids)
        return {source_id: source_id in mapped for source_id in ids}

    def capture(
        self, source: Source, *, save_as_origin: bool = False,
        user_harness: ProjectHarness | None = None, anchor: Project | None = None,
    ) -> RevisionSelection:
        """Explicitly capture live bytes or select a clean managed copy by its pin."""
        files, pin, project = self._source(source)
        if isinstance(source, UserAsset) and user_harness is not None:
            _validate_user_source(source, files, user_harness)
        digest = _files_digest(files)
        if pin is not None and not save_as_origin:
            if pin.installed_digest != digest:
                raise MutationError("Save modified managed bytes as a new origin before transferring them.", 409)
            self._put(files, expected=digest)
            return self._select(source, digest, pin.source_id, pin.revision, observed_pin=pin, source_project=project, managed=pin)
        self._put(files, expected=digest)
        source_id = self._origins.assign(source)
        if save_as_origin and pin is not None:
            # A self-origin would follow edits at the installation it is meant
            # to describe. Never reissue that portable source identity.
            if source_id == pin.source_id:
                raise MutationError("The installation is already attached as this origin.", 409)
        return self._select(
            source, digest, source_id, digest, observed_pin=pin, source_project=project,
            attachment=source, user_harness=user_harness, anchor=anchor,
        )

    def cached_revision(self, digest: str) -> bool:
        try:
            return self._get(digest) is not None
        except MutationError:
            return False

    def check_updates(self, destination: ProjectAssetLocator) -> UpdateCheck:
        target = self._target(destination)
        pin = self._require_pin(target)
        if target.asset is None:
            local = "missing"
        else:
            local = "pinned" if _files_digest(target.asset.files) == pin.installed_digest else "modified"
        source = self._origins.get(pin.source_id)
        if source is None:
            return UpdateCheck(local, "unmapped")
        try:
            files, source_pin, source_project = self._source(source)
            if source.family != destination.family or source == destination or (
                source_pin is not None and source_pin.source_id == pin.source_id
            ):
                raise _unavailable()
        except MutationError:
            return UpdateCheck(local, "unavailable")
        digest = self._put(files)
        if digest == pin.revision:
            return UpdateCheck(local, "current")
        selection = self._select(
            source, digest, pin.source_id, digest, observed_pin=source_pin, source_project=source_project,
            attachment=source, anchor=target.project,
        )
        return UpdateCheck(local, "update_available", selection)

    def preview_install(
        self, destination: ProjectAssetLocator, selection_token: UUID, *, link_existing: bool = False,
    ) -> TransferPreview:
        return self._preview(destination, "install", self._selection(selection_token), link_existing=link_existing)

    def verify_selection_request(
        self, token: UUID, revision: str, source: Source | None, *, user_harness: ProjectHarness | None = None,
    ) -> None:
        selection = self._selection(token)
        if (
            selection.summary.revision != revision or (source is not None and selection.source != source)
            or (isinstance(source, UserAsset) and selection.user_harness != user_harness)
        ):
            raise _stale()

    def preview_update(
        self, destination: ProjectAssetLocator, selection_token: UUID, *, replace_local: bool = False,
    ) -> TransferPreview:
        return self._preview(destination, "update", self._selection(selection_token), replace_local=replace_local)

    def preview_resync(self, destination: ProjectAssetLocator, *, revision: str | None = None) -> TransferPreview:
        return self._preview(destination, "resync", None, expected_revision=revision)

    def preview_reconnect(
        self, destination: ProjectAssetLocator, candidate: Source, *, verified_revision: str | None = None,
        user_harness: ProjectHarness | None = None,
    ) -> ReconnectPreview:
        target = self._target(destination)
        pin = self._require_pin(target)
        if verified_revision is not None and pin.revision != verified_revision:
            raise _stale()
        self._check_endpoints(candidate, destination)
        files, candidate_pin, candidate_project = self._source(candidate)
        if isinstance(candidate, UserAsset) and user_harness is not None:
            _validate_user_source(candidate, files, user_harness)
        if (candidate_pin is not None and candidate_pin.source_id == pin.source_id) or _files_digest(files) != pin.revision:
            raise MutationError("The candidate does not prove an independent source for the pinned revision.", 409)
        self._put(files, expected=pin.revision)
        preview = ReconnectPreview(uuid4(), destination, candidate, pin.source_id, pin.revision)
        self._remember(self._previews, preview.token, _Reconnect(
            preview, target.state, self._origins.get(pin.source_id), candidate_project,
        ))
        return preview

    def reconnect(self, destination: ProjectAssetLocator, token: UUID) -> InstallPin:
        """Confirm the reviewed mapping for future updates using a single-use token."""
        pending = self._take(destination, token, _Reconnect)
        if not isinstance(pending, _Reconnect):
            raise _stale()
        target = self._target(destination)
        if target.state != pending.before:
            raise _stale()
        pin = self._require_pin(target)
        try:
            files, candidate_pin, candidate_project = self._source(pending.preview.candidate)
        except MutationError:
            raise _stale() from None
        source_id = pending.preview.source_id
        if (candidate_pin is not None and candidate_pin.source_id == source_id) or (
            _files_digest(files) != pending.preview.verified_revision or candidate_project != pending.candidate_project
        ):
            raise _stale()
        self._put(files, expected=pending.preview.verified_revision)
        if not self._origins.bind(source_id, pending.previous, pending.preview.candidate):
            raise _stale()
        return pin

    def pending(self, destination: ProjectAssetLocator) -> tuple[UUID, ...]:
        _asset_path(destination)
        return self.pending_in_checkout(destination.project_id, destination.harness, destination.family)

    def pending_in_checkout(self, project_id: UUID, harness: ProjectHarness, family: ProjectFamily) -> tuple[UUID, ...]:
        project = self._registry.get(project_id)
        with self._registry.open_checkout(project_id, harness, family) as fd:
            if FileIdentity.from_stat(os.fstat(fd)) != project.identity.root:
                raise _stale()
            return self._publication(project).pending()

    def apply(self, destination: ProjectAssetLocator, token: UUID) -> TransferResult:
        pending = self._take(destination, token, _Transfer)
        return self._apply_reviewed(pending)

    def apply_for_project(self, project_id: UUID, token: UUID, *, confirm_replacement: bool) -> TransferResult:
        pending = self._take(project_id, token, _Transfer, confirm_replacement=confirm_replacement)
        return self._apply_reviewed(pending)

    def _apply_reviewed(self, pending: _Transfer | _Reconnect) -> TransferResult:
        if not isinstance(pending, _Transfer):
            raise _stale()
        try:
            result = self._apply(pending)
        except MutationError as error:
            self._record(pending, "failed", error_type=error.code or type(error).__name__)
            raise
        self._record(pending, "succeeded" if result.transaction_id else "no_change")
        return result

    def _record(self, pending: _Transfer, outcome: str, *, error_type: str | None = None) -> None:
        if self._audit is not None:
            try:
                self._audit.append(
                    family=pending.destination.family,
                    operation=pending.effect,
                    parameters={"harness": pending.destination.harness},
                    target_paths=(pending.pin.relative_path.as_posix(), LOCKFILE_NAME),
                    outcome=outcome,
                    error_type=error_type,
                )
            except OSError:
                pass  # The publication journal remains authoritative for write outcomes.

    def _apply(self, pending: _Transfer) -> TransferResult:
        destination = pending.destination
        publisher = self._publication(pending.before.project)
        if publisher.pending():
            raise MutationError("The checkout has an interrupted publication.", 409, code="recovery_required")
        if pending.selection is not None:
            self._verify_selection(pending.selection)
        files = self._get(pending.pin.installed_digest)
        if files is None:
            raise _unavailable()
        try:
            target = self._target(destination)
        except MutationError:
            raise _stale() from None
        lock_bytes = self._lock_bytes(target, pending.pin)
        if target.state != pending.before or self._git(target, destination, files, lock_bytes) != pending.git_stamp:
            raise _stale()
        if pending.effect == "no_change":
            return TransferResult(destination, pending.pin, None)

        writes: list[Write] = []
        package = destination.family == "skills"
        if pending.effect != "link_existing":
            if target.first_missing is not None:
                expanded = _physical_files(target.path, files, package)
                members = tuple(
                    RevisionFile(path.relative_to(target.first_missing).as_posix(), file.content, file.executable)
                    for path, file in expanded.items()
                )
                writes.append(Write(target.first_missing, target.parent, None, members))
            else:
                content = files if package else files[0].content
                mode = 0o755 if package or files[0].executable else 0o644
                writes.append(Write(
                    target.path, target.parent, target.asset.stamp if target.asset else None, content, mode,
                    expected_mode=target.asset.mode if target.asset else None,
                ))
        lock = target.lockfile
        writes.append(Write(
            _LOCK_PATH, target.project.identity.root, lock.stamp if lock else None, lock_bytes,
            lock.mode if lock else 0o644, expected_mode=lock.mode if lock else None,
        ))
        def before_publish(path: PurePosixPath) -> None:
            current = self._target(destination)
            if path == _LOCK_PATH and len(writes) == 2:
                unchanged_lock = current.state.lockfile == target.state.lockfile
                exact_payload = current.asset is not None and _files_digest(current.asset.files) == pending.pin.installed_digest
                if current.project != target.project or not unchanged_lock or not exact_payload:
                    raise _stale()
            elif path != writes[0].path or current.state != target.state:
                raise _stale()
            if self._git(current, destination, files, lock_bytes) != pending.git_stamp:
                raise _stale()
            if pending.selection is not None:
                self._verify_selection(pending.selection)

        transaction = publisher.apply(tuple(writes), before_publish=before_publish, purpose="asset_transfer")
        if pending.effect == "link_existing":
            # Link only writes the lockfile. Preserve the existing object and
            # detect outside edits that raced its unchanged-file verification.
            try:
                linked = self._target(destination)
            except MutationError:
                linked = None
            if linked is None or linked.asset != target.asset or linked.pin != pending.pin:
                raise MutationError(
                    "The lockfile was published, but the existing asset changed during linking.",
                    409, code="link_drift",
                )
        return TransferResult(destination, pending.pin, transaction)

    def _preview(
        self,
        destination: ProjectAssetLocator,
        operation: Literal["install", "update", "resync"],
        selection: _Selection | None,
        *,
        link_existing: bool = False,
        replace_local: bool = False,
        expected_revision: str | None = None,
    ) -> TransferPreview:
        target = self._target(destination)
        current = target.pin
        before_files = self._files(target)
        actual = _files_digest(before_files) if target.asset else None
        if selection is None:
            current = self._require_pin(target)
            if expected_revision is not None and expected_revision != current.revision:
                raise _stale()
            files = before_files if actual == current.installed_digest else self._get(current.installed_digest)
            if files is None:
                raise _unavailable()
            pin = current
            renderer = "pinned-rendition-v1"
        else:
            self._check_endpoints(selection.source, destination)
            self._verify_selection(selection)
            if operation == "update":
                previous = self._require_pin(target)
                if selection.summary.source_id != previous.source_id:
                    raise MutationError("An update must use a revision of the pinned origin.", 409)
                if selection.summary.revision == previous.revision:
                    raise MutationError("The selected revision is already pinned. Use Resync to restore it.", 409)
            rendition = self._rendition(selection, destination)
            files, renderer = rendition.files, rendition.version
            pin = InstallPin(
                destination.harness, destination.family, destination.slug,
                selection.summary.source_id, selection.summary.revision, _files_digest(files),
            )
        _validate_rendition(destination, files)
        effect: TransferEffect = operation
        if current == pin and actual == pin.installed_digest:
            effect = "no_change"
        elif operation == "install" and (current is not None or target.asset is not None):
            if current is None and actual == pin.installed_digest and link_existing:
                effect = "link_existing"
            else:
                effect = "collision"
        elif operation == "update" and current is not None and actual not in {None, current.installed_digest}:
            if not replace_local:
                effect = "collision"
        elif link_existing:
            raise MutationError("Linking requires an existing unmanaged asset.", 409)

        package = destination.family == "skills"
        changes = _diff(target.path, before_files, files, package=package, include_text=True)
        local_changes = None
        if current is not None and actual != current.installed_digest:
            baseline = files if current.installed_digest == pin.installed_digest else self._get(current.installed_digest)
            if baseline is not None:
                local_changes = _diff(target.path, baseline, before_files, package=package)
        token = None if effect == "collision" else uuid4()
        replaces_existing = target.asset is not None and effect in {"update", "resync"}
        expires_at = None
        if token is not None:
            git_stamp = self._git(target, destination, files, self._lock_bytes(target, pin))
            self._put(files, expected=pin.installed_digest)
            expires_at = self._remember(self._previews, token, _Transfer(
                destination, effect, pin, replaces_existing, target.state, git_stamp, selection,
            ))
        return TransferPreview(
            token, expires_at, destination, target.path, effect, pin, renderer, changes, local_changes, replaces_existing,
        )

    @staticmethod
    def _lock_bytes(target: _Target, pin: InstallPin) -> bytes:
        if target.pin == pin and target.lockfile is not None:
            return target.lockfile.files[0].content
        return encode_lockfile((*(old for old in target.pins if old.target != pin.target), pin))

    def _git(
        self, target: _Target, destination: ProjectAssetLocator, files: tuple[RevisionFile, ...], lock_bytes: bytes,
    ) -> str:
        if len(lock_bytes) > _MAX_LOCK:
            raise MutationError("The proposed project lockfile exceeds the size limit.", 422)
        physical = _physical_files(target.path, files, destination.family == "skills")
        proposed = tuple((path, file.content, file.executable) for path, file in sorted(physical.items()))
        lock_exec = target.lockfile.files[0].executable if target.lockfile is not None else False
        return self._validate_git(target.project, target.path, (*proposed, (_LOCK_PATH, lock_bytes, lock_exec)))

    @staticmethod
    def _files(target: _Target) -> tuple[RevisionFile, ...]:
        return target.asset.files if target.asset else ()

    @staticmethod
    def _require_pin(target: _Target) -> InstallPin:
        if target.pin is None:
            raise MutationError("The project destination has no managed pin.", 409)
        return target.pin

    @staticmethod
    def _check_endpoints(source: Source, destination: ProjectAssetLocator) -> None:
        if source.family != destination.family or source == destination:
            raise MutationError("Select distinct source and destination assets of the same family.", 422)

    def _source(self, source: Source) -> tuple[tuple[RevisionFile, ...], InstallPin | None, Project | None]:
        if isinstance(source, UserAsset):
            _user_slug(source)
            files = self._read_user(source)
            if files is None:
                raise _unavailable()
            return files, None, None
        target = self._target(source)
        if target.asset is None:
            raise _unavailable()
        _validate_rendition(source, target.asset.files)
        return target.asset.files, target.pin, target.project

    def _target(self, destination: ProjectAssetLocator) -> _Target:
        path = _asset_path(destination)
        project = self._registry.get(destination.project_id)
        with self._registry.open_checkout(destination.project_id, destination.harness, destination.family) as fd:
            try:
                if FileIdentity.from_stat(os.fstat(fd)) != project.identity.root:
                    raise _stale()
                gitlinks = _read_gitlinks(project, path.parts[0])
                path_key = tuple(_fold(part) for part in path.parts)
                for gitlink in gitlinks:
                    key = tuple(_fold(part) for part in gitlink)
                    common = min(len(key), len(path_key))
                    if key[:common] == path_key[:common]:
                        raise MutationError("The asset overlaps a Git submodule boundary.", 422)
                with ExitStack() as stack:
                    target = self._read_target(stack, project, fd, path, destination.family == "skills")
                _verify_checkout_root(project)
                return target
            except (OSError, ValueError):
                raise MutationError("The checkout asset or lockfile could not be safely read.", 422) from None

    @staticmethod
    def _read_target(stack: ExitStack, project: Project, fd: int, path: PurePosixPath, package: bool) -> _Target:
        budget = _ScanBudget()
        lock = _read_asset(fd, LOCKFILE_NAME, package=False, limit=_MAX_LOCK) if _alias(fd, LOCKFILE_NAME, budget) else None
        try:
            pins = decode_lockfile(lock.files[0].content) if lock else ()
        except LockfileError as error:
            raise MutationError(str(error), 409, code="invalid_lockfile") from None
        parent, first_missing = fd, None
        for index, part in enumerate(path.parts[:-1]):
            if not _alias(parent, part, budget):
                first_missing = PurePosixPath(*path.parts[:index + 1])
                break
            parent = _open_child(stack, parent, part, project.identity.root.device)
        asset = None
        if first_missing is None and _alias(parent, path.name, budget):
            asset = _read_asset(parent, path.name, package=package, limit=_MAX_MARKDOWN)
        return _Target(project, path, FileIdentity.from_stat(os.fstat(parent)), first_missing, asset, lock, pins)

    def _rendition(self, selection: _Selection, destination: ProjectAssetLocator) -> Rendition:
        files = self._get(selection.observed_digest)
        if files is None:
            raise _unavailable()
        if selection.managed is not None:
            if not isinstance(selection.source, ProjectAssetLocator):
                raise _unavailable()
            if selection.managed.revision == selection.observed_digest or selection.source.harness == destination.harness:
                return Rendition("verified-installed-copy-v1", files)
            origin = self._origins.get(selection.managed.source_id)
            raw = self._get(selection.managed.revision)
            if origin is None or origin.family != destination.family or origin == destination or raw is None:
                raise _unavailable()
            return self._render(origin, destination, raw)
        return self._render(selection.source, destination, files)

    def _verify_selection(self, selection: _Selection) -> None:
        if selection.attachment is not None and self._origins.get(selection.summary.source_id) != selection.attachment:
            raise _stale()
        try:
            files, current, project = self._source(selection.source)
            anchor = self._registry.get(selection.anchor.id) if selection.anchor else None
        except MutationError:
            raise _stale() from None
        if (
            _files_digest(files) != selection.observed_digest or current != selection.observed_pin
            or project != selection.source_project or anchor != selection.anchor
        ):
            raise _stale()
        digest = selection.summary.revision
        if selection.managed is None and self._get(digest) is None:
            raise _unavailable()

    def _get(self, digest: str) -> tuple[RevisionFile, ...] | None:
        try:
            return self._revisions.get(digest)
        except RevisionStoreError:
            raise MutationError("The local revision could not be verified.", 409, code="revision_integrity") from None

    def _put(self, files: tuple[RevisionFile, ...], *, expected: str | None = None) -> str:
        _files_digest(files)
        try:
            return self._revisions.put(files, expected_digest=expected)
        except RevisionStoreError:
            raise MutationError("The local revision could not be verified or stored.", 409, code="revision_integrity") from None

    def _select(
        self, source: Source, digest: str, source_id: UUID, revision: str, *,
        observed_pin: InstallPin | None, source_project: Project | None,
        managed: InstallPin | None = None, attachment: Source | None = None,
        user_harness: ProjectHarness | None = None, anchor: Project | None = None,
    ) -> RevisionSelection:
        summary = RevisionSelection(uuid4(), source_id, revision)
        self._remember(self._selections, summary.token, _Selection(
            summary, source, managed, digest, observed_pin, source_project, attachment, user_harness, anchor,
        ))
        return summary

    def _selection(self, token: UUID) -> _Selection:
        with self._mutex:
            entry = self._selections.get(token)
            if entry is None or entry[0] <= self._now():
                raise _stale()
            return entry[1]

    def _remember(self, records: dict[UUID, tuple[float, _T]], token: UUID, data: _T) -> float:
        with self._mutex:
            now = self._now()
            for old in tuple(records):
                if records[old][0] <= now:
                    del records[old]
            if len(records) >= _TOKEN_LIMIT:
                del records[next(iter(records))]
            expires_at = now + TRANSFER_TOKEN_TTL_SECONDS
            records[token] = (expires_at, data)
            return expires_at

    def _take(
        self, destination: ProjectAssetLocator | UUID, token: UUID, expected: type[_Transfer] | type[_Reconnect],
        *, confirm_replacement: bool = True,
    ) -> _Transfer | _Reconnect:
        with self._mutex:
            entry = self._previews.get(token)
            if entry is None or entry[0] <= self._now() or not isinstance(entry[1], expected):
                raise _stale()
            record = entry[1]
            reviewed = record.destination if isinstance(record, _Transfer) else record.preview.destination
            if (reviewed.project_id if isinstance(destination, UUID) else reviewed) != destination:
                raise _stale()
            if isinstance(record, _Transfer) and record.replaces_existing and not confirm_replacement:
                raise MutationError(
                    "Explicit confirmation is required to replace the local asset.",
                    409, code="replacement_confirmation_required",
                )
            return self._previews.pop(token)[1]
