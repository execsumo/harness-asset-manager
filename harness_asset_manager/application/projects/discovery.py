"""Read-only inventory of the catalog's root-level project asset targets."""

from __future__ import annotations

import os
import re
import select
import stat
import subprocess
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import PurePosixPath
from time import monotonic
from typing import Literal
from uuid import UUID

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError
from ruamel.yaml.events import AliasEvent, CollectionEndEvent, CollectionStartEvent

from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import PROJECT_CAPABILITIES, ProjectHarness

from .contracts import SINGLE_FILE_NAME, RevisionFile, probe_file, revision_digest
from .registry import FileIdentity, Project, ProjectRegistry, open_directory

AssetFamily = Literal["skills", "agents", "slash_commands"]
LocalStatus = Literal["unmanaged", "pinned", "modified", "missing", "invalid", "collision"]
SourceStatus = Literal["unmapped", "unavailable", "current", "update_available"]
_SLUG = re.compile(r"[a-z0-9](?:[a-z0-9_-]{0,126}[a-z0-9])?")
_TARGETS = {
    (entry.harness, entry.family): PurePosixPath(entry.path_template)
    for entry in PROJECT_CAPABILITIES if "{slug}" in entry.path_template
}
_CLAUDE_INVOCATIONS: tuple[AssetFamily, ...] = ("skills", "slash_commands")
_MAX_DIRECTORY_ENTRIES = 4096
_MAX_PACKAGE_ENTRIES = 512
_MAX_DEPTH = 16
_MAX_FILE_BYTES = 8 * 1024 * 1024
_MAX_MARKDOWN_BYTES = 256 * 1024
_MAX_DESCRIPTION_CHARS = 1024
_MAX_PACKAGE_BYTES = 16 * 1024 * 1024
_MAX_INVENTORY_BYTES = 128 * 1024 * 1024
_MAX_INVENTORY_ENTRIES = 16384
_MAX_INDEX_OUTPUT = 8 * 1024 * 1024
_GIT_TIMEOUT = 5


@dataclass(frozen=True)
class ProjectAssetLocator:
    project_id: UUID
    harness: ProjectHarness
    family: AssetFamily
    slug: str


@dataclass(frozen=True)
class AssetPin:
    source_id: UUID
    revision: str
    installed_digest: str


@dataclass(frozen=True)
class SourceObservation:
    status: SourceStatus = "unmapped"
    available_revision: str | None = None


@dataclass(frozen=True)
class DiscoveredAsset:
    locator: ProjectAssetLocator
    relative_path: str
    local_status: LocalStatus
    digest: str | None = None
    pin: AssetPin | None = None
    source: SourceObservation = SourceObservation()
    reason: str | None = None
    description: str | None = None


@dataclass(frozen=True)
class DiscoveryIssue:
    """A filesystem problem for which the locator contract has no valid slug."""

    relative_path: str
    reason: str


@dataclass(frozen=True)
class DiscoveryResult:
    items: tuple[DiscoveredAsset, ...]
    issues: tuple[DiscoveryIssue, ...]


@dataclass
class _ScanBudget:
    remaining_entries: int = _MAX_INVENTORY_ENTRIES
    remaining_bytes: int = _MAX_INVENTORY_BYTES

    def consume(self, *, entries: int = 0, size: int = 0) -> None:
        self.remaining_entries -= entries
        self.remaining_bytes -= size
        if self.remaining_entries < 0 or self.remaining_bytes < 0:
            raise _InventoryLimit("Project inventory exceeds the scan limit.", 422)


class _InventoryLimit(MutationError):
    pass


@dataclass(frozen=True)
class _Observation:
    path: PurePosixPath
    digest: str | None = None
    invocation: str | None = None
    status: Literal["missing", "invalid", "collision"] | None = None
    reason: str | None = None
    description: str | None = None


class ProjectAssetDiscovery:
    def __init__(self, registry: ProjectRegistry) -> None:
        self._registry = registry

    def scan(
        self,
        project_id: UUID,
        harness: ProjectHarness,
        family: AssetFamily,
        *,
        pins: Mapping[str, AssetPin] | None = None,
        sources: Mapping[str, SourceObservation] | None = None,
    ) -> DiscoveryResult:
        """Inventory one target using caller-supplied, already validated pin/source data.

        Inputs are keyed by the slug within this exact project, harness and family.
        No pin, User library, origin or recovery state is read by discovery.
        """
        template = _TARGETS.get((harness, family))
        if template is None:
            raise MutationError("That harness and family have no project asset target.", 422)
        if os.scandir not in os.supports_fd:
            raise MutationError("Descriptor-relative project inventory is unavailable.", 422)
        pins = pins or {}
        sources = sources or {}
        if any(not _SLUG.fullmatch(slug) for slug in pins.keys() | sources.keys()):
            raise MutationError("Invalid project inventory slug.", 422)

        project = self._registry.get(project_id)
        observations: dict[AssetFamily, dict[str, _Observation]] = {}
        issues: list[DiscoveryIssue] = []
        budget = _ScanBudget()
        families = _CLAUDE_INVOCATIONS if harness == "claude" and family in _CLAUDE_INVOCATIONS else (family,)
        with self._registry.open_checkout(project_id, harness, family) as root_fd:
            gitlinks = _read_gitlinks(project, template.parts[0])
            for target_family in families:
                target = _TARGETS[harness, target_family]
                required = pins.keys() if target_family == family else ()
                observations[target_family] = _scan_target(
                    root_fd, target, harness, target_family, gitlinks, required, budget, issues,
                )
            _verify_checkout_root(project)

        collisions = _invocation_collisions(observations) if families == _CLAUDE_INVOCATIONS else set()
        items = []
        for slug, observed in sorted(observations[family].items()):
            pin = pins.get(slug)
            if (family, slug) in collisions:
                status, reason = "collision", "Claude project assets share an invocation name."
            elif observed.status is not None:
                status, reason = observed.status, observed.reason
            elif pin is None:
                status, reason = "unmanaged", None
            else:
                status = "pinned" if observed.digest == pin.installed_digest else "modified"
                reason = None
            items.append(DiscoveredAsset(
                locator=ProjectAssetLocator(project_id, harness, family, slug),
                relative_path=_display_path(observed.path),
                local_status=status,
                digest=observed.digest,
                pin=pin,
                source=sources.get(slug, SourceObservation()),
                reason=reason,
                description=observed.description,
            ))
        return DiscoveryResult(tuple(items), tuple(sorted(issues, key=lambda issue: issue.relative_path)))


def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", name.casefold())


def _display_path(path: PurePosixPath) -> str:
    return path.as_posix().encode("utf-8", "backslashreplace").decode("utf-8")


def _verify_checkout_root(project: Project) -> None:
    try:
        with open_directory(project.root) as current_fd:
            marker = os.stat(".git", dir_fd=current_fd, follow_symlinks=False)
            if (
                FileIdentity.from_stat(os.fstat(current_fd)) == project.identity.root
                and FileIdentity.from_stat(marker) == project.identity.marker
            ):
                return
    except OSError:
        pass
    raise MutationError("The registered checkout changed during discovery.", 409)


def _read_gitlinks(project: Project, harness_dir: str) -> tuple[tuple[str, ...], ...]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
        GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
    )
    _verify_checkout_root(project)
    try:
        with subprocess.Popen(
            ["git", "--no-pager", "-C", str(project.root), "-c", "core.fsmonitor=false",
             "--literal-pathspecs", "ls-files", "--stage", "-z", "--", harness_dir],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        ) as process:
            assert process.stdout is not None
            deadline = monotonic() + _GIT_TIMEOUT
            output = bytearray()
            try:
                while select.select([process.stdout], [], [], max(0, deadline - monotonic()))[0]:
                    if monotonic() >= deadline:
                        raise TimeoutError
                    chunk = os.read(process.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > _MAX_INDEX_OUTPUT:
                        raise ValueError
                else:
                    raise TimeoutError
                if process.wait(timeout=max(0, deadline - monotonic())) != 0:
                    raise ValueError
            finally:
                if process.poll() is None:
                    process.kill()
    except (OSError, subprocess.SubprocessError, ValueError):
        raise MutationError("The Git index could not be safely inspected for project boundaries.", 422) from None
    _verify_checkout_root(project)

    paths = set()
    for entry in bytes(output).split(b"\0"):
        if entry.startswith(b"160000 "):
            _, _, path = entry.partition(b"\t")
            paths.add(PurePosixPath(os.fsdecode(path)).parts)
    return tuple(sorted(paths))


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _names(fd: int, limit: int, budget: _ScanBudget) -> list[str]:
    names = []
    with os.scandir(fd) as entries:
        for entry in entries:
            budget.consume(entries=1)
            names.append(entry.name)
            if len(names) > limit:
                raise MutationError("Project asset directory exceeds the entry limit.", 422)
    return sorted(names)


def _open_child(stack: ExitStack, parent_fd: int, name: str, device: int) -> int:
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    stack.callback(os.close, fd)
    if os.fstat(fd).st_dev != device:
        raise MutationError("Cross-filesystem project directories are unavailable.", 422)
    try:
        os.stat(".git", dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return fd
    raise MutationError("Nested checkout paths are unavailable.", 422)


def _open_target(
    stack: ExitStack, root_fd: int, parent: PurePosixPath, device: int, budget: _ScanBudget,
) -> tuple[int, list[tuple[int, str, tuple[int, ...]]]]:
    fd = root_fd
    opened = []
    for component in parent.parts:
        aliases = [name for name in _names(fd, _MAX_DIRECTORY_ENTRIES, budget) if _fold(name) == component]
        if not aliases:
            raise FileNotFoundError
        if aliases != [component]:
            raise MutationError("Project target directory has an ambiguous or noncanonical name.", 422)
        child_fd = _open_child(stack, fd, component, device)
        opened.append((fd, component, _stamp(os.fstat(child_fd))))
        fd = child_fd
    return fd, opened


def _scan_target(
    root_fd: int,
    template: PurePosixPath,
    harness: ProjectHarness,
    family: AssetFamily,
    gitlinks: tuple[tuple[str, ...], ...],
    required: Iterable[str],
    budget: _ScanBudget,
    issues: list[DiscoveryIssue],
) -> dict[str, _Observation]:
    parent = template.parent
    required_slugs = set(required)
    size = len(parent.parts)
    groups: dict[str, set[str]] = defaultdict(set)
    blocked: set[str] = set()
    observations = {}
    root_problem = None
    names: list[str] = []
    device = os.fstat(root_fd).st_dev
    with ExitStack() as stack:
        fd = None
        try:
            for parts in gitlinks:
                folded = tuple(map(_fold, parts))
                if parent.parts[:len(parts)] == folded:
                    raise MutationError("Project target crosses a Git submodule boundary.", 422)
                if len(parts) > size and folded[:size] == parent.parts:
                    # The first component is the asset even when the link is inside it.
                    blocked.add(parts[size])
            fd, opened = _open_target(stack, root_fd, parent, device, budget)
            names = _names(fd, _MAX_DIRECTORY_ENTRIES, budget)
        except _InventoryLimit:
            raise
        except FileNotFoundError:
            fd = None
        except (OSError, MutationError) as error:
            fd = None
            root_problem = str(error) if isinstance(error, MutationError) else "Project target directory could not be safely opened."

        if root_problem is not None:
            issues.append(DiscoveryIssue(parent.as_posix(), root_problem))
        for name in sorted(set(names) | blocked):
            slug = _candidate_slug(template, name)
            if slug is None:
                continue
            if not _SLUG.fullmatch(slug):
                issues.append(DiscoveryIssue(_display_path(parent / name), "Invalid project asset slug."))
                continue
            groups[slug].add(name)
        for slug in sorted(groups.keys() | required_slugs):
            expected = template.name.format(slug=slug)
            path = parent / expected
            occupants = groups.get(slug, set())
            if len(occupants) > 1:
                observations[slug] = _Observation(path, status="collision", reason="Ambiguous asset names after case or Unicode normalization.")
            elif root_problem is not None:
                observations[slug] = _Observation(path, status="invalid", reason=root_problem)
            elif not occupants:
                observations[slug] = _Observation(path, status="missing")
            else:
                actual = next(iter(occupants))
                if actual in blocked:
                    observations[slug] = _Observation(parent / actual, status="invalid", reason="Asset crosses a Git submodule boundary.")
                elif actual != expected:
                    observations[slug] = _Observation(parent / actual, status="invalid", reason="Asset name does not match its canonical path.")
                elif fd is not None:
                    observations[slug] = _read_asset(fd, path, harness, family, device, budget)
        if fd is not None:
            for parent_fd, component, initial in opened:
                try:
                    unchanged = initial == _stamp(os.stat(component, dir_fd=parent_fd, follow_symlinks=False))
                except OSError:
                    unchanged = False
                if not unchanged:
                    raise MutationError("The project target directory changed during discovery.", 409)
    return observations


def _candidate_slug(template: PurePosixPath, name: str) -> str | None:
    folded = _fold(name)
    suffix = template.suffix
    if suffix:
        return folded[:-len(suffix)] if folded.endswith(suffix) else None
    return folded if not name.startswith(".") else None


def _read_asset(
    parent_fd: int, path: PurePosixPath, harness: ProjectHarness, family: AssetFamily,
    device: int, budget: _ScanBudget,
) -> _Observation:
    try:
        if family == "skills":
            files = _read_package(parent_fd, path.name, device, budget)
            document = next((file.content for file in files if file.name == "SKILL.md"), None)
            if document is None:
                raise MutationError("Skill package is missing SKILL.md.", 422)
        else:
            file = _read_file(parent_fd, path.name, SINGLE_FILE_NAME, _MAX_MARKDOWN_BYTES, budget)
            document, files = file.content, [file]
        invocation, description = _inspect_markdown_metadata(document, harness, family)
        return _Observation(path, revision_digest(files), invocation, description=description)
    except _InventoryLimit:
        raise
    except MutationError as error:
        if error.status == 409:
            raise
        return _Observation(path, status="invalid", reason=str(error))
    except OSError:
        return _Observation(path, status="invalid", reason="Project asset could not be safely opened.")


def _read_file(fd: int, name: str, logical_name: str, limit: int, budget: _ScanBudget) -> RevisionFile:
    before = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if before.st_size > limit:
        raise MutationError("Project asset file exceeds the byte limit.", 422)
    budget.consume(size=before.st_size)
    probe = probe_file(fd, PurePosixPath(name), max_bytes=max(1, limit))
    current = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if probe is None or _stamp(before) != _stamp(current) or probe.stamp.identity != FileIdentity.from_stat(before):
        raise MutationError("Project asset file changed during discovery.", 409)
    return RevisionFile(logical_name, probe.content, bool(before.st_mode & stat.S_IXUSR))


def _read_package(
    parent_fd: int, name: str, device: int, budget: _ScanBudget, *,
    stamps: dict[str, tuple[int, ...]] | None = None,
) -> list[RevisionFile]:
    files: list[RevisionFile] = []
    entries_left = _MAX_PACKAGE_ENTRIES
    bytes_left = _MAX_PACKAGE_BYTES

    def walk(parent: int, name: str, prefix: str, depth: int) -> None:
        nonlocal entries_left, bytes_left
        if depth > _MAX_DEPTH:
            raise MutationError("Skill package exceeds the directory depth limit.", 422)
        with ExitStack() as stack:
            fd = _open_child(stack, parent, name, device)
            initial = _stamp(os.fstat(fd))
            if stamps is not None:
                stamps[prefix] = initial
            children = _names(fd, entries_left, budget)
            entries_left -= len(children)
            if len({_fold(child) for child in children}) != len(children):
                raise MutationError("Skill package contains ambiguous filenames after case or Unicode normalization.", 422)
            for child in children:
                _validate_package_component(child)
                logical_name = prefix + child
                info = os.stat(child, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    walk(fd, child, logical_name + "/", depth + 1)
                    continue
                file_limit = _MAX_MARKDOWN_BYTES if logical_name == "SKILL.md" else _MAX_FILE_BYTES
                if info.st_size > bytes_left:
                    raise MutationError("Skill package exceeds the total byte limit.", 422)
                file = _read_file(fd, child, logical_name, min(file_limit, bytes_left), budget)
                if stamps is not None:
                    if _stamp(info) != _stamp(os.stat(child, dir_fd=fd, follow_symlinks=False)):
                        raise MutationError("Skill package changed during discovery.", 409)
                    stamps[logical_name] = _stamp(info)
                bytes_left -= len(file.content)
                files.append(file)
            if (initial != _stamp(os.fstat(fd))
                    or initial != _stamp(os.stat(name, dir_fd=parent, follow_symlinks=False))):
                raise MutationError("Skill package changed during discovery.", 409)

    walk(parent_fd, name, "", 0)
    return files


def _validate_package_component(name: str) -> None:
    if (_fold(name) == ".git" or name.endswith((".", " "))
            or any(character in '<>:"\\|?*' or unicodedata.category(character) in {"Cc", "Cs"} for character in name)):
        raise MutationError("Skill package contains an invalid relative filename.", 422)


def _inspect_markdown(document: bytes, harness: ProjectHarness, family: AssetFamily) -> str | None:
    """Validate project asset Markdown and return its Claude Skill invocation name, if any."""
    return _inspect_markdown_metadata(document, harness, family)[0]


def _inspect_markdown_metadata(
    document: bytes, harness: ProjectHarness, family: AssetFamily,
) -> tuple[str | None, str | None]:
    """Validate project asset Markdown; return its invocation name and frontmatter description."""
    try:
        text = document.decode("utf-8-sig")
    except UnicodeError:
        raise MutationError("Project asset Markdown must be UTF-8.", 422) from None
    if "\0" in text or not text.strip():
        raise MutationError("Project asset Markdown is empty or contains a NUL byte.", 422)

    lines = text.splitlines(keepends=True)
    metadata: dict = {}
    if lines[0].strip() == "---":
        end = next((i for i, line in enumerate(lines[1:], 1) if line.rstrip("\r\n") == "---"), None)
        if end is None:
            raise MutationError("Project asset Markdown has unterminated frontmatter.", 422)
        frontmatter = "".join(lines[1:end])
        yaml = YAML(typ="safe")
        try:
            depth = 0
            for count, event in enumerate(yaml.parse(frontmatter)):
                depth += isinstance(event, CollectionStartEvent) - isinstance(event, CollectionEndEvent)
                if count > 4096 or depth > 32 or isinstance(event, AliasEvent):
                    raise ValueError
            loaded = yaml.load(frontmatter)
        except (YAMLError, ValueError, OverflowError, RecursionError):
            raise MutationError("Project asset Markdown has invalid or unsupported YAML frontmatter.", 422) from None
        if loaded is not None and not isinstance(loaded, dict):
            raise MutationError("Project asset frontmatter must be a YAML mapping.", 422)
        metadata = loaded or {}
    for key in ("name", "description"):
        value = metadata.get(key)
        if (key in metadata or family == "agents" or harness == "codex") and (
            not isinstance(value, str) or not value.strip()
        ):
            raise MutationError("Project asset frontmatter requires nonempty name and description values when applicable.", 422)
    name = metadata.get("name")
    invocation = name.strip() if harness == "claude" and family == "skills" and isinstance(name, str) else None
    description = metadata.get("description")
    summary = " ".join(description.split())[:_MAX_DESCRIPTION_CHARS] if isinstance(description, str) else ""
    return invocation, summary or None


def _invocation_collisions(
    observations: Mapping[AssetFamily, Mapping[str, _Observation]],
) -> set[tuple[AssetFamily, str]]:
    names: dict[str, set[tuple[AssetFamily, str]]] = defaultdict(set)
    for family, rows in observations.items():
        for slug, row in rows.items():
            if row.digest is not None:
                names[slug].add((family, slug))
            if row.invocation is not None:
                names[_fold(row.invocation)].add((family, slug))
    return {locator for group in names.values() if len(group) > 1 for locator in group}
