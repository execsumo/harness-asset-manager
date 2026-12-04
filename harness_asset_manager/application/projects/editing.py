"""Review and publish direct edits to registered project assets."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import PurePosixPath

from harness_asset_manager.errors import MutationError
from harness_asset_manager.hashing import hash_bytes

from .contracts import FileProbe, RevisionFile, probe_file, revision_digest
from .discovery import (
    _CLAUDE_INVOCATIONS,
    _MAX_DIRECTORY_ENTRIES,
    _MAX_MARKDOWN_BYTES,
    _MAX_PACKAGE_BYTES,
    _TARGETS,
    AssetFamily,
    ProjectAssetLocator,
    _fold,
    _inspect_markdown,
    _invocation_collisions,
    _names,
    _Observation,
    _open_child,
    _read_gitlinks,
    _read_package,
    _scan_target,
    _ScanBudget,
    _stamp,
    _verify_checkout_root,
)
from .filesystem import Write
from .git_portability import GitCandidate, git_portability_fingerprint
from .lockfile import LOCKFILE_NAME, LockfileError, decode_lockfile, project_asset_path
from .publication_storage import PublicationStorage
from .registry import FileIdentity, Project, ProjectRegistry

MAX_EDIT_BYTES = _MAX_MARKDOWN_BYTES
_LOCKFILE_LIMIT = 1024 * 1024


@dataclass(frozen=True)
class AssetEdit:
    path: PurePosixPath
    content: str
    digest: str


@dataclass(frozen=True)
class _AssetState:
    project: Project
    parent: FileIdentity
    missing: PurePosixPath | None
    probe: FileProbe | None
    mode: int | None
    digest: str | None
    package_size: int


def stale_edit() -> MutationError:
    return MutationError("The project or asset changed. Reopen it before saving.", 409, code="stale_preview")


def check_location(project: Project, revision: int | None, *, required: bool) -> None:
    if revision is None:
        if required:
            raise MutationError("The project location revision is required for creation.", 422)
        return
    if revision != getattr(project, "location_revision", 0):
        raise stale_edit()


def review_digest(project: Project, path: PurePosixPath, *observations: object) -> str:
    # Scope the opaque stamp to this registration, including explicit relinks,
    # and to the reviewed path and filesystem observation.
    stamp = (project.id, path.as_posix(), project.identity, getattr(project, "location_revision", 0), observations)
    return hash_bytes(repr(stamp).encode("utf-8"))


def require_ready(storage: PublicationStorage, project: Project) -> None:
    if storage.pending(project.id, project.root, project.identity.root):
        raise MutationError("The checkout has an interrupted publication.", 409, code="recovery_required")


def canonical_entry(fd: int, name: str, budget: _ScanBudget) -> bool:
    aliases = [entry for entry in _names(fd, _MAX_DIRECTORY_ENTRIES, budget) if _fold(entry) == _fold(name)]
    if aliases and aliases != [name]:
        raise MutationError("The project path has an ambiguous or noncanonical name.", 409, code="collision")
    return bool(aliases)


def reject_gitlink(path: PurePosixPath, gitlinks: tuple[tuple[str, ...], ...]) -> None:
    parts = tuple(map(_fold, path.parts))
    for link in gitlinks:
        folded = tuple(map(_fold, link))
        size = min(len(parts), len(folded))
        if folded[:size] == parts[:size]:
            raise MutationError("The project path overlaps a Git submodule boundary.", 422)


def _asset_path(locator: ProjectAssetLocator) -> PurePosixPath:
    try:
        return project_asset_path(locator.harness, locator.family, locator.slug)
    except LockfileError as error:
        raise MutationError(str(error), 422) from None


def _primary_path(locator: ProjectAssetLocator, path: PurePosixPath) -> PurePosixPath:
    return path / "SKILL.md" if locator.family == "skills" else path


def _invocation_check(
    root: int, locator: ProjectAssetLocator, path: PurePosixPath, invocation: str | None,
    gitlinks: tuple[tuple[str, ...], ...], budget: _ScanBudget,
) -> None:
    if locator.harness != "claude" or locator.family not in _CLAUDE_INVOCATIONS:
        return
    proposed = {locator.slug}
    if invocation is not None:
        proposed.add(_fold(invocation))
    observations: dict[AssetFamily, dict[str, _Observation]] = {}
    for family in _CLAUDE_INVOCATIONS:
        template = _TARGETS["claude", family]
        issues = []
        rows = _scan_target(root, template, "claude", family, gitlinks, (), budget, issues)
        if any(issue.relative_path == template.parent.as_posix() for issue in issues):
            raise MutationError("The Claude invocation namespace could not be safely inspected.", 422)
        occupied = set(rows)
        if family == locator.family:
            occupied.discard(locator.slug)
        if proposed.intersection(occupied):
            raise MutationError("Claude project assets share an invocation name.", 409, code="collision")
        observations[family] = rows
    observations[locator.family][locator.slug] = _Observation(path, "candidate", invocation)
    if (locator.family, locator.slug) in _invocation_collisions(observations):
        raise MutationError("Claude project assets share an invocation name.", 409, code="collision")


def _check_unpinned_creation(root: int, path: PurePosixPath, budget: _ScanBudget) -> None:
    if not canonical_entry(root, LOCKFILE_NAME, budget):
        return
    lock = probe_file(root, PurePosixPath(LOCKFILE_NAME), max_bytes=_LOCKFILE_LIMIT)
    if lock is None:
        raise stale_edit()
    try:
        pins = decode_lockfile(lock.content)
    except LockfileError:
        raise MutationError("The project lockfile could not be safely read.", 409, code="invalid_lockfile") from None
    if any(pin.relative_path == path for pin in pins):
        raise MutationError("A project pin already reserves this destination.", 409, code="collision")


class ProjectAssetEditing:
    def __init__(self, registry: ProjectRegistry) -> None:
        self._registry = registry

    def read(self, locator: ProjectAssetLocator) -> AssetEdit:
        path = _asset_path(locator)
        project = self._registry.get(locator.project_id)
        return self._read(project, locator, path)

    def _read(self, project: Project, locator: ProjectAssetLocator, path: PurePosixPath) -> AssetEdit:
        with self._observe(project, locator, path) as state:
            if state.probe is None or state.digest is None:
                raise MutationError("The project asset does not exist.", 404)
            return AssetEdit(_primary_path(locator, path), state.probe.content.decode("utf-8"), state.digest)

    def save(
        self, locator: ProjectAssetLocator, content: str, expected: str | None, location_revision: int | None,
        *, storage: PublicationStorage,
    ) -> AssetEdit:
        path = _asset_path(locator)
        primary = _primary_path(locator, path)
        project = self._registry.get(locator.project_id)
        check_location(project, location_revision, required=expected is None)
        require_ready(storage, project)
        try:
            candidate = content.encode("utf-8")
        except UnicodeError:
            raise MutationError("Project asset Markdown must be UTF-8.", 422) from None
        if len(candidate) > MAX_EDIT_BYTES:
            raise MutationError("Project asset Markdown exceeds the byte limit.", 422)
        invocation = _inspect_markdown(candidate, locator.harness, locator.family)

        with self._observe(project, locator, path, candidate=(invocation, expected)) as before:
            if before.digest != expected:
                raise stale_edit()
            if before.probe is not None and before.probe.content == candidate:
                assert before.digest is not None
                return AssetEdit(primary, content, before.digest)
            prior_size = len(before.probe.content) if before.probe is not None else 0
            if locator.family == "skills" and before.package_size - prior_size + len(candidate) > _MAX_PACKAGE_BYTES:
                raise MutationError("The edited skill exceeds the project package byte limit.", 422)
            mode = before.mode if before.mode is not None else 0o644
            if mode & ~0o777 or not mode & 0o400:
                raise MutationError("The project asset file mode cannot be preserved.", 422)
            if before.missing is not None and before.missing != primary:
                member = RevisionFile(primary.relative_to(before.missing).as_posix(), candidate, False)
                write = Write(before.missing, before.parent, None, (member,))
            else:
                write = Write(
                    primary, before.parent, before.probe.stamp if before.probe else None,
                    candidate, mode=mode, expected_mode=before.mode,
                )
            git_candidate = GitCandidate(primary, candidate, bool(mode & stat.S_IXUSR))
            git_stamp = git_portability_fingerprint(project.root, path, (git_candidate,))

            def before_publish(target: PurePosixPath) -> None:
                if target != write.path:
                    raise stale_edit()
                if git_portability_fingerprint(project.root, path, (git_candidate,)) != git_stamp:
                    raise stale_edit()
                with self._observe(project, locator, path, candidate=(invocation, expected)) as current:
                    if current != before:
                        raise stale_edit()

            storage.journal_for(project.id, project.root, project.identity.root).apply(
                (write,), before_publish=before_publish, purpose="asset_transfer",
            )
        # Open the published document afresh to obtain the new filesystem stamp.
        result = self._read(project, locator, path)
        if result.content != content:
            raise stale_edit()
        return result

    @contextmanager
    def _observe(
        self, project: Project, locator: ProjectAssetLocator, path: PurePosixPath, *,
        candidate: tuple[str | None, str | None] | None = None,
    ) -> Iterator[_AssetState]:
        primary = _primary_path(locator, path)
        with self._registry.open_checkout(project.id, locator.harness, locator.family) as root, ExitStack() as stack:
            try:
                if FileIdentity.from_stat(os.fstat(root)) != project.identity.root:
                    raise stale_edit()
                gitlinks = _read_gitlinks(project, path.parts[0])
                reject_gitlink(path, gitlinks)
                budget = _ScanBudget()
                parent = root
                chain: list[tuple[int, str, FileIdentity]] = []
                missing = None
                for index, name in enumerate(primary.parts):
                    if not canonical_entry(parent, name, budget):
                        missing = PurePosixPath(*primary.parts[:index + 1])
                        break
                    if index != len(primary.parts) - 1:
                        child = _open_child(stack, parent, name, project.identity.root.device)
                        chain.append((parent, name, FileIdentity.from_stat(os.fstat(child))))
                        parent = child

                probe: FileProbe | None = None
                mode: int | None = None
                digest: str | None = None
                package_size = 0
                invocation = None
                parent_identity = FileIdentity.from_stat(os.fstat(parent))
                if missing is None:
                    info = os.stat(primary.name, dir_fd=parent, follow_symlinks=False)
                    probe = probe_file(parent, PurePosixPath(primary.name), max_bytes=MAX_EDIT_BYTES)
                    if probe is None or probe.stamp.identity != FileIdentity.from_stat(info):
                        raise stale_edit()
                    mode = stat.S_IMODE(info.st_mode)
                    invocation = _inspect_markdown(probe.content, locator.harness, locator.family)
                    package_stamps: dict[str, tuple[int, ...]] = {}
                    package_digest = None
                    if locator.family == "skills":
                        source_fd, name, _ = chain[-1]
                        files = _read_package(source_fd, name, project.identity.root.device, budget, stamps=package_stamps)
                        if package_stamps.get("SKILL.md") != _stamp(info):
                            raise stale_edit()
                        package_size = sum(len(file.content) for file in files)
                        package_digest = revision_digest(files)
                    digest = review_digest(
                        project, primary, parent_identity, probe.stamp, _stamp(info),
                        package_digest, tuple(sorted(package_stamps.items())),
                    )
                elif locator.family == "skills" and missing == primary:
                    # The directory exists, but it does not hold a referenceable skill.
                    raise MutationError("The project skill directory is already occupied.", 409, code="collision")

                if candidate is not None:
                    invocation, expected = candidate
                    if expected != digest:
                        raise stale_edit()
                    if missing is not None:
                        _check_unpinned_creation(root, path, budget)
                if probe is not None or candidate is not None:
                    _invocation_check(root, locator, path, invocation, gitlinks, budget)

                for parent_fd, name, identity in reversed(chain):
                    if FileIdentity.from_stat(os.stat(name, dir_fd=parent_fd, follow_symlinks=False)) != identity:
                        raise stale_edit()
                if missing is not None:
                    if canonical_entry(parent, missing.name, budget):
                        raise stale_edit()
                elif _stamp(info) != _stamp(os.stat(primary.name, dir_fd=parent, follow_symlinks=False)):
                    raise stale_edit()
                _verify_checkout_root(project)
                if self._registry.get(project.id) != project:
                    raise stale_edit()
            except FileNotFoundError:
                raise stale_edit() from None
            except (OSError, ValueError):
                raise MutationError("The project asset could not be safely read.", 422) from None
            yield _AssetState(project, parent_identity, missing, probe, mode, digest, package_size)
