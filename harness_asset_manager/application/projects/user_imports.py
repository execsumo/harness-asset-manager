"""Create-only Project → User imports and their machine-local provenance receipts."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from threading import Lock
from time import monotonic
from typing import Literal, Protocol
from uuid import UUID, uuid4

import tomli_w

from harness_asset_manager.application.agents.ledger import AgentBindingLedger
from harness_asset_manager.application.agents.parser import parse_agent_document
from harness_asset_manager.application.agents.store import AgentStore
from harness_asset_manager.application.skills.package import parse_skill_manifest_text
from harness_asset_manager.application.skills.store import SkillStore
from harness_asset_manager.application.slash_commands.codecs import (
    parse_slash_command_document,
)
from harness_asset_manager.application.slash_commands.store import (
    SlashCommandStore,
    validate_command,
)
from harness_asset_manager.application.slash_commands.sync_state import (
    SlashCommandSyncStateStore,
)
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness import HarnessKernelService

from .contracts import SINGLE_FILE_NAME, ObjectExpectation, RevisionFile
from .discovery import (
    ProjectAssetLocator,
    _fold,
    _names,
    _read_gitlinks,
    _ScanBudget,
    _verify_checkout_root,
)
from .filesystem import Write
from .registry import FileIdentity, ProjectRegistry, open_directory
from .transfers import (
    FileChange,
    ProjectTransfers,
    UserAsset,
    _asset_path,
    _diff,
    _files_digest,
    _read_asset,
    _stale,
    _Target,
    _TargetState,
    _unavailable,
    _user_slug,
    _validate_rendition,
)
from .user_import_reservations import UserBindingReservations

_TOKEN_TTL = 300
_TOKEN_LIMIT = 32
_CANONICAL_FILE_LIMIT = 8 * 1024 * 1024
_STAGE_ORDER = ("asset", "receipt")

ImportStage = Literal["asset", "receipt"]


@dataclass(frozen=True)
class ImportReceipt:
    destination: UserAsset
    imported_from: ProjectAssetLocator
    source_id: UUID
    source_revision: str
    project_digest: str
    canonical_digest: str
    renderer_version: str

    def encode(self) -> bytes:
        return (json.dumps({
            "schemaVersion": 1,
            "destination": {"family": self.destination.family, "slug": self.destination.slug},
            "importedFrom": {
                "projectId": str(self.imported_from.project_id),
                "harness": self.imported_from.harness,
                "family": self.imported_from.family,
                "slug": self.imported_from.slug,
            },
            "sourceId": str(self.source_id),
            "sourceRevision": self.source_revision,
            "projectDigest": self.project_digest,
            "canonicalDigest": self.canonical_digest,
            "rendererVersion": self.renderer_version,
        }, indent=2) + "\n").encode("utf-8")


@dataclass(frozen=True)
class ImportCreation:
    """One absent entry under a verified parent, possibly containing a new directory tree."""

    logical_path: Path
    parent: Path
    write: Write


@dataclass(frozen=True)
class ImportPublicationPlan:
    asset: ImportCreation
    receipt: ImportCreation
    locks: tuple[Path, ...]


class UserImportPublication(Protocol):
    """Trusted, purpose-scoped journal for two exclusive creates.

    Hold the supplied existing HAM locks in order and a shared import journal lock.
    The composition must prepare lock parents before preview so lock acquisition
    cannot change a reviewed absent publication path.
    Verify parent identities using held no-follow descriptors and stage on the
    relevant devices. Persist one intent containing both physical and logical
    paths, staged identities, content hashes and modes before calling either
    guard. Call the guard immediately before each exclusive publication in
    asset/receipt order. Verify the published prefix at each stage and before
    reporting success. Retain unknown objects and record partial outcomes,
    including guard refusal after durable intent. Unsupported platforms or
    storage layouts must fail closed.
    """

    def pending(self) -> tuple[UUID, ...]:
        """List pending User import intents without writes or replay."""
        ...

    def apply(
        self, plan: ImportPublicationPlan, *, before_publish: Callable[[ImportStage], None],
    ) -> UUID: ...

    def confirm_published(
        self, transaction_id: UUID, *, asset: Path, receipt: Path, locks: tuple[Path, ...],
    ) -> None:
        """Finalize only a fully published, exact User import with these logical paths.

        A staged-only or asset-only intent, unknown hashes or identities, or
        another journal purpose must fail with recovery_required and retain every
        object. Preview authority is process-local. Generic recovery must never
        replay any User import publication after restart.
        """
        ...


@dataclass(frozen=True)
class UserImportPreview:
    token: UUID
    destination_path: Path
    receipt_path: Path
    receipt: ImportReceipt
    changes: tuple[FileChange, ...]
    expires_at_monotonic: float


@dataclass(frozen=True)
class UserImportResult:
    receipt: ImportReceipt
    transaction_id: UUID


@dataclass(frozen=True)
class _Preview:
    summary: UserImportPreview
    source_state: _TargetState
    head: ObjectExpectation
    plan: ImportPublicationPlan
    skill_name: str | None


def _collision() -> MutationError:
    return MutationError("The canonical asset or import receipt is already occupied.", 409, code="collision")


def _overlaps(first: Path, second: Path) -> bool:
    common = min(len(first.parts), len(second.parts))
    return tuple(map(_fold, first.parts[:common])) == tuple(map(_fold, second.parts[:common]))


def _create(
    path: Path, content: bytes | tuple[RevisionFile, ...], mode: int, *, tree_mode: int = 0o755,
) -> ImportCreation:
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Publication paths must be absolute and canonical.")
    for parent in path.parents:
        try:
            with open_directory(parent) as fd:
                parts = path.relative_to(parent).parts
                if any(_fold(name) == _fold(parts[0]) for name in _names(fd, 4096, _ScanBudget())):
                    raise _collision()
                identity = FileIdentity.from_stat(os.fstat(fd))
        except FileNotFoundError:
            continue
        if len(parts) == 1:
            return ImportCreation(path, parent, Write(PurePosixPath(parts[0]), identity, None, content, mode))
        tail = PurePosixPath(*parts[1:])
        files = (
            (RevisionFile(tail.as_posix(), content, bool(mode & stat.S_IXUSR)),)
            if isinstance(content, bytes)
            else tuple(RevisionFile((tail / file.name).as_posix(), file.content, file.executable) for file in content)
        )
        return ImportCreation(path, parent, Write(PurePosixPath(parts[0]), identity, None, files, tree_mode))
    raise ValueError("No verified publication parent.")


def _read_source(registry: ProjectRegistry, source: ProjectAssetLocator) -> tuple[_Target, ObjectExpectation]:
    """Use the same verified checkout snapshot and portable pin as project transfers."""
    path = _asset_path(source)
    project = registry.get(source.project_id)
    with registry.open_checkout(source.project_id, source.harness, source.family) as fd:
        try:
            if FileIdentity.from_stat(os.fstat(fd)) != project.identity.root:
                raise _stale()
            # Git resolves the linked-worktree metadata path. Verify the opened
            # directory against the registration before reading its HEAD.
            env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            env.update(GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
            result = subprocess.run(
                ["git", "-C", str(project.root), "-c", "core.fsmonitor=false", "rev-parse", "--absolute-git-dir"],
                env=env, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5,
            )
            git_dir = Path(os.fsdecode(result.stdout.removesuffix(b"\n")))
            for gitlink in _read_gitlinks(project, path.parts[0]):
                if _overlaps(Path(*gitlink), Path(path)):
                    raise MutationError("The source overlaps a Git submodule boundary.", 422)
            with ExitStack() as stack:
                git_fd = stack.enter_context(open_directory(git_dir))
                if FileIdentity.from_stat(os.fstat(git_fd)) != project.identity.git_dir:
                    raise _stale()
                head = _read_asset(git_fd, "HEAD", package=False, limit=4096)
                target = ProjectTransfers._read_target(stack, project, fd, path, source.family == "skills")
                if head is None or head != _read_asset(git_fd, "HEAD", package=False, limit=4096):
                    raise _stale()
            _verify_checkout_root(project)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise MutationError("The checkout asset or lockfile could not be safely read.", 422) from None
    if target.asset is None:
        raise _unavailable()
    _validate_rendition(source, target.asset.files)
    return target, head.stamp


def _canonical_files(
    destination: UserAsset, path: Path, files: tuple[RevisionFile, ...],
) -> tuple[tuple[RevisionFile, ...], str, str | None]:
    try:
        if destination.family == "skills":
            markdown = next(file for file in files if file.name == "SKILL.md")
            manifest = parse_skill_manifest_text(markdown.content.decode("utf-8"))
            return files, "user-exact-v1", manifest.declared_name
        if destination.family == "agents":
            agent = parse_agent_document(files[0].content.decode("utf-8"), slug=destination.slug, path=path)
            if not agent.description:
                raise ValueError("Missing canonical agent description.")
            return files, "user-exact-v1", None

        command = parse_slash_command_document(
            destination.slug, files[0].content.decode("utf-8-sig"), "frontmatter_markdown",
        )
        validate_command(command)
        # This matches SlashCommandStore._write_command_path without running its writer.
        document: dict[str, object] = {
            "name": command.name, "description": command.description.strip(), "prompt": command.prompt.rstrip(),
        }
        if command.frontmatter:
            document["frontmatter"] = list(command.frontmatter)
        content = tomli_w.dumps(document).encode("utf-8")
        return (RevisionFile(SINGLE_FILE_NAME, content, False),), "claude-command-to-user-toml-v1", None
    except (MutationError, ValueError, StopIteration):
        raise MutationError("The project asset is incompatible with the canonical User format.", 422) from None


class ProjectUserImports:
    """Import into a canonical User store without invoking its binding workflows."""

    def __init__(
        self,
        registry: ProjectRegistry,
        skills: SkillStore,
        agents: AgentStore,
        commands: SlashCommandStore,
        *,
        kernel: HarnessKernelService,
        agent_ledger: AgentBindingLedger,
        agent_reconcile_lock: Path,
        command_sync_state: SlashCommandSyncStateStore,
        shared_data_dir: Path,
        local_receipts: Path,
        publication: UserImportPublication,
        prepare: Callable[[Path, Path, tuple[Path, ...]], None] | None = None,
        now: Callable[[], float] = monotonic,
    ) -> None:
        if any(not path.is_absolute() or ".." in path.parts for path in (shared_data_dir, local_receipts)):
            raise ValueError("User import roots must be canonical absolute paths.")
        if any(
            _overlaps(store.resolve(), local_receipts.resolve())
            for store in (shared_data_dir, skills.root, agents.agents_root, commands.paths.root)
        ):
            raise ValueError("Import receipts must be stored outside the shared library.")
        self._registry = registry
        self._skills = skills
        self._agents = agents
        self._commands = commands
        self._receipts = local_receipts
        self._reservations = UserBindingReservations(kernel, skills, agent_ledger, command_sync_state)
        self._locks = {
            "skills": (skills.lock_path,),
            "agents": (agent_reconcile_lock, agent_ledger.lock_path),
            "slash_commands": (commands.lock_path, command_sync_state.lock_path),
        }
        self._publication = publication
        self._prepare = prepare
        self._now = now
        self._mutex = Lock()
        self._previews: dict[UUID, tuple[float, _Preview]] = {}

    def clear_previews(self) -> None:
        """Require a new review if imports are turned off and later re-enabled."""
        with self._mutex:
            self._previews.clear()

    def preview(
        self, source: ProjectAssetLocator, destination: UserAsset, *, revision: str | None = None,
    ) -> UserImportPreview:
        path, receipt_path = self._paths(destination)
        if not isinstance(source, ProjectAssetLocator) or source.family != destination.family:
            raise MutationError("Project-to-User import requires a same-family checkout asset.", 422)
        if self.pending():
            raise MutationError("A User import requires recovery.", 409, code="recovery_required")
        target, head = _read_source(self._registry, source)
        assert target.asset is not None
        project_digest = _files_digest(target.asset.files)
        pin = target.pin
        if pin is not None and pin.installed_digest != project_digest:
            raise MutationError("The installed project asset differs from its pin.", 409, code="source_modified")
        source_revision = pin.revision if pin else project_digest
        if revision is not None and revision != source_revision:
            raise _stale()

        files, renderer, skill_name = _canonical_files(destination, path, target.asset.files)
        receipt = ImportReceipt(
            destination, source, pin.source_id if pin else uuid4(), source_revision, project_digest,
            _files_digest(files), renderer,
        )
        package = destination.family == "skills"
        content = files if package else files[0].content
        mode = 0o755 if package or files[0].executable else 0o644
        try:
            self._check_bindings(destination, path, receipt_path, skill_name)
            if self._prepare is not None:
                self._prepare(path, receipt_path, self._locks[destination.family])
            asset = _create(path, content, mode)
            receipt_entry = _create(receipt_path, receipt.encode(), 0o600, tree_mode=0o700)
        except (OSError, ValueError):
            raise MutationError("The User import destination could not be verified.", 503) from None
        if _overlaps(asset.parent / asset.write.path, receipt_entry.parent / receipt_entry.write.path):
            raise MutationError("The canonical asset and receipt publication paths overlap.", 422)
        plan = ImportPublicationPlan(asset, receipt_entry, self._locks[destination.family])
        changes = _diff(PurePosixPath(path.name), (), files, package=package)
        with self._mutex:
            now = self._now()
            self._previews = {key: item for key, item in self._previews.items() if item[0] > now}
            if len(self._previews) >= _TOKEN_LIMIT:
                self._previews.pop(next(iter(self._previews)))
            expires = now + _TOKEN_TTL
            summary = UserImportPreview(uuid4(), path, receipt_path, receipt, changes, expires)
            self._previews[summary.token] = expires, _Preview(summary, target.state, head, plan, skill_name)
        return summary

    def apply(
        self, destination: UserAsset, token: UUID, *, source: ProjectAssetLocator | None = None,
    ) -> UserImportResult:
        with self._mutex:
            if source is not None:
                candidate = self._previews.get(token)
                if candidate is None or (
                    candidate[1].summary.receipt.imported_from != source
                    or candidate[1].summary.receipt.destination != destination
                ):
                    raise _stale()
            stored = self._previews.pop(token, None)
        if stored is None or stored[0] <= self._now() or stored[1].summary.receipt.destination != destination:
            raise _stale()
        preview = stored[1]
        if self.pending():
            raise MutationError("A User import requires recovery.", 409, code="recovery_required")
        self._revalidate(preview, "asset")
        steps = iter(_STAGE_ORDER)
        expected = next(steps, None)

        def guard(stage: ImportStage) -> None:
            nonlocal expected
            if stage != expected or (stage == "asset" and stored[0] <= self._now()):
                raise _stale()
            self._revalidate(preview, stage)
            expected = next(steps, None)

        transaction = self._publication.apply(preview.plan, before_publish=guard)
        if expected is not None:
            raise MutationError("User import publication did not complete both guards.", 503)
        return UserImportResult(preview.summary.receipt, transaction)

    def pending(self) -> tuple[UUID, ...]:
        return self._publication.pending()

    def confirm_published(self, destination: UserAsset, transaction_id: UUID) -> None:
        asset, receipt = self._paths(destination)
        self._publication.confirm_published(
            transaction_id, asset=asset, receipt=receipt, locks=self._locks[destination.family],
        )

    def _paths(self, destination: UserAsset) -> tuple[Path, Path]:
        _user_slug(destination)
        if destination.family == "skills":
            path = self._skills.root / destination.slug
        elif destination.family == "agents":
            path = self._agents.path_for(destination.slug)
        else:
            path = self._commands.command_path(destination.slug)
        receipt = self._receipts / destination.family / f"{destination.slug}.json"
        if any(
            _overlaps(path, project.root) or _overlaps(receipt, project.root)
            for project in self._registry.list()
        ):
            raise MutationError("User import paths must be outside registered checkouts.", 422)
        return path, receipt

    def _check_bindings(self, destination: UserAsset, path: Path, receipt: Path, skill_name: str | None) -> None:
        self._reservations.check(destination, path, receipt, skill_name)
        if destination.family == "agents":
            for sidecar in (
                self._agents.codex_extras_path(destination.slug),
                self._agents.hermes_extras_path(destination.slug),
                self._agents.mcp_bindings_path(destination.slug),
            ):
                _create(sidecar, b"", 0o644)  # Verify absence without creating anything.

    def _revalidate(self, preview: _Preview, stage: ImportStage) -> None:
        summary, plan = preview.summary, preview.plan
        destination = summary.receipt.destination
        try:
            if self._paths(destination) != (summary.destination_path, summary.receipt_path):
                raise _stale()
            source, head = _read_source(self._registry, summary.receipt.imported_from)
            if source.state != preview.source_state or head != preview.head:
                raise _stale()
            self._check_bindings(destination, summary.destination_path, summary.receipt_path, preview.skill_name)
            receipt = _create(summary.receipt_path, summary.receipt.encode(), 0o600, tree_mode=0o700)
            if receipt != plan.receipt:
                raise _stale()
            if stage == "receipt":
                with open_directory(summary.destination_path.parent) as parent:
                    asset = _read_asset(
                        parent, summary.destination_path.name,
                        package=destination.family == "skills", limit=_CANONICAL_FILE_LIMIT,
                    )
                if asset is None or _files_digest(asset.files) != summary.receipt.canonical_digest:
                    raise _stale()
            elif _recheck_creation(plan.asset) != plan.asset:
                raise _stale()
        except (MutationError, OSError, ValueError):
            raise _stale() from None


def _recheck_creation(creation: ImportCreation) -> ImportCreation:
    # Recheck the staged entry rather than attempting to nest its content again.
    physical_path = creation.parent / creation.write.path
    assert creation.write.mode is not None
    current = _create(physical_path, creation.write.content, creation.write.mode)
    return ImportCreation(creation.logical_path, current.parent, current.write)
