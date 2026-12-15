from __future__ import annotations

import json
import os
import stat
import subprocess
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import Iterator, Literal
from uuid import UUID, uuid4

from harness_asset_manager.atomic_files import atomic_write_text, file_lock
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import (
    PROJECT_CAPABILITIES,
    ProjectFamily,
    ProjectHarness,
)

RootStatus = Literal["available", "missing", "replaced", "device_changed", "unavailable"]
_LOCK_TIMEOUT = 5.0


@dataclass(frozen=True)
class FileIdentity:
    device: int
    inode: int
    birth_ns: int | None

    @classmethod
    def from_stat(cls, info: os.stat_result) -> FileIdentity:
        birth = getattr(info, "st_birthtime", None)
        birth_ns = getattr(info, "st_birthtime_ns", None)
        if birth_ns is None and birth is not None:
            birth_ns = round(birth * 1_000_000_000)
        return cls(info.st_dev, info.st_ino, birth_ns)


@dataclass(frozen=True)
class CheckoutIdentity:
    root: FileIdentity
    marker: FileIdentity
    git_dir: FileIdentity

    def device_number_changed(self, current: CheckoutIdentity) -> bool:
        # Require a single consistent remap, with birth times (not just inode numbers).
        previous_entries = (self.root, self.marker, self.git_dir)
        current_entries = (current.root, current.marker, current.git_dir)
        return (
            self.root.device != current.root.device
            and all(
                (old.device != self.root.device and old == new)
                or (old.device == self.root.device and new.device == current.root.device
                    and old.birth_ns is not None and old == replace(new, device=old.device))
                for old, new in zip(previous_entries, current_entries, strict=True)
            )
        )


@dataclass(frozen=True)
class Project:
    id: UUID
    root: Path
    identity: CheckoutIdentity
    name: str
    enabled_harnesses: tuple[ProjectHarness, ...]
    location_revision: int = 0


@contextmanager
def open_directory(path: Path) -> Iterator[int]:
    """Open a canonical absolute path without following any component's symlink."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Expected a canonical absolute directory.")
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        raise OSError("Descriptor-relative directory walks are unavailable.")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open(path.anchor, flags)
        stack.callback(os.close, fd)
        for part in path.parts[1:]:
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


def _checkout_identity(root: Path, root_fd: int) -> CheckoutIdentity:
    marker = os.stat(".git", dir_fd=root_fd, follow_symlinks=False)
    if not (stat.S_ISDIR(marker.st_mode) or (stat.S_ISREG(marker.st_mode) and marker.st_nlink == 1)):
        raise ValueError("Unsupported checkout marker.")

    # rev-parse does not run hooks, filters, helpers, or network operations.
    # Ignore inherited Git routing/config overrides and user/global config.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    result = subprocess.run(
        ["git", "-C", str(root), "-c", "core.fsmonitor=false", "rev-parse",
         "--show-toplevel", "--absolute-git-dir"],
        env=env, capture_output=True, check=True, timeout=5,
    )
    worktree, git_dir = (Path(os.fsdecode(path)) for path in result.stdout.splitlines())
    root_identity = FileIdentity.from_stat(os.fstat(root_fd))
    if not worktree.is_absolute():
        raise ValueError("Git did not report a checkout root.")
    with open_directory(worktree.resolve(strict=True)) as git_root_fd:
        if FileIdentity.from_stat(os.fstat(git_root_fd)) != root_identity:
            raise ValueError("Path is not the root of this Git checkout.")
    with open_directory(git_dir) as git_fd:
        git_identity = FileIdentity.from_stat(os.fstat(git_fd))
    marker_identity = FileIdentity.from_stat(marker)
    with open_directory(root) as current_root:
        if (
            FileIdentity.from_stat(os.fstat(current_root)) != root_identity
            or FileIdentity.from_stat(os.stat(".git", dir_fd=current_root, follow_symlinks=False)) != marker_identity
        ):
            raise ValueError("Checkout changed during validation.")
    return CheckoutIdentity(root_identity, marker_identity, git_identity)


def _enabled_harnesses(harnesses: tuple[str, ...]) -> tuple[ProjectHarness, ...]:
    allowed: set[ProjectHarness] = {capability.harness for capability in PROJECT_CAPABILITIES}
    if any(harness not in allowed for harness in harnesses) or len(set(harnesses)) != len(harnesses):
        raise MutationError("Expected distinct harnesses with declared project targets.", 422)
    selected: list[ProjectHarness] = [harness for harness in allowed if harness in harnesses]
    selected.sort()
    return tuple(selected)


def _ancestor_identities(directory: Path) -> Iterator[FileIdentity]:
    for ancestor in (directory, *directory.parents):
        try:
            yield FileIdentity.from_stat(ancestor.stat())
        except FileNotFoundError:
            continue


def registry_path(state_dir: Path, data_dir: Path, default_data_dir: Path | None = None) -> Path | None:
    # Default installations and --state-dir can co-locate state and portable data.
    # Physical ancestor checks also handle case aliases on case-insensitive mounts.
    try:
        state = state_dir.resolve()
        default_data = (default_data_dir or data_dir).resolve()
        active_data = data_dir.resolve()
        local_dir = default_data.with_name(default_data.name + "-local") if _contains(default_data, state) else state
        if _contains(active_data, local_dir):
            return None
    except (OSError, RuntimeError, ValueError):
        # Project registry path failures must not stop existing User APIs at boot.
        return None
    return local_dir / "project-registry.json"


def _contains(parent: Path, child: Path) -> bool:
    return child.is_relative_to(parent) or (
        parent.exists() and FileIdentity.from_stat(parent.stat()) in _ancestor_identities(child)
    )


class ProjectRegistry:
    def __init__(self, path: Path | None) -> None:
        self._storage = path

    @property
    def _path(self) -> Path:
        if self._storage is None:
            raise MutationError("Machine-local project registry storage is unavailable.", 503)
        return self._storage

    @property
    def _lock(self) -> Path:
        return self._path.with_suffix(".lock")

    def _check_storage(self) -> None:
        if self._path.parent.resolve() != self._path.parent:
            raise MutationError("Project registry storage must use a direct local path.", 503)
        for path in (self._path, self._lock):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise MutationError("Project registry storage requires regular single-link files.", 503)

    def _load(self) -> dict[UUID, Project]:
        try:
            self._check_storage()
            text = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except (OSError, RuntimeError, UnicodeError):
            raise MutationError("Project registry is unreadable.", 503) from None
        try:
            payload = json.loads(text)
            if type(payload["version"]) is not int or payload["version"] != 1:
                raise ValueError
            records: dict[UUID, Project] = {}
            for row in payload["projects"]:
                project_id = UUID(row["id"])
                root = Path(row["root"])
                name = row["name"]
                harnesses = row["enabled_harnesses"]
                location_revision = row.get("location_revision", 0)
                if (
                    not root.is_absolute() or ".." in root.parts or project_id in records
                    or not isinstance(name, str) or not isinstance(harnesses, list)
                    or not all(isinstance(harness, str) for harness in harnesses)
                    or type(location_revision) is not int or location_revision < 0
                ):
                    raise ValueError
                records[project_id] = Project(
                    project_id, root, CheckoutIdentity(
                        root=FileIdentity(**row["identity"]["root"]),
                        marker=FileIdentity(**row["identity"]["marker"]),
                        git_dir=FileIdentity(**row["identity"]["git_dir"]),
                    ), name, _enabled_harnesses(tuple(harnesses)), location_revision,
                )
            return records
        except (AttributeError, KeyError, MutationError, TypeError, ValueError):
            raise MutationError("Project registry has an invalid or unsupported format.", 503) from None

    def _save(self, projects: dict[UUID, Project]) -> None:
        rows = [
            {**asdict(project), "id": str(project.id), "root": str(project.root)}
            for project in projects.values()
        ]
        atomic_write_text(self._path, json.dumps({"version": 1, "projects": rows}, indent=2) + "\n")

    @contextmanager
    def _locked(self, *, shared: bool) -> Iterator[None]:
        with ExitStack() as stack:
            try:
                self._check_storage()
                stack.enter_context(file_lock(self._lock, shared=shared, timeout=_LOCK_TIMEOUT))
                self._check_storage()
            except TimeoutError:
                raise MutationError("The machine-local project registry is busy. Try again.", 503) from None
            except (OSError, RuntimeError, ValueError):
                raise MutationError("Could not lock the machine-local project registry.", 503) from None
            yield

    def publication_lock(self) -> AbstractContextManager[None]:
        """Keep registry mutations outside the publication and journal locks."""
        return self._locked(shared=True)

    @contextmanager
    def _edit(self) -> Iterator[dict[UUID, Project]]:
        try:
            with self._locked(shared=False):
                yield self._load()
        except (OSError, RuntimeError, ValueError):
            raise MutationError("Could not update the machine-local project registry.", 503) from None

    def list(self) -> list[Project]:
        return list(self._load().values())

    @staticmethod
    def _require(projects: dict[UUID, Project], project_id: UUID) -> Project:
        project = projects.get(project_id)
        if project is None:
            raise MutationError("Project is not registered.", 404)
        return project

    def get(self, project_id: UUID) -> Project:
        return self._require(self._load(), project_id)

    def register(self, path: str, name: str, enabled_harnesses: tuple[str, ...]) -> tuple[Project, bool]:
        harnesses = _enabled_harnesses(enabled_harnesses)
        root, identity = self._verify_candidate(path)
        with self._edit() as projects:
            for project in projects.values():
                if project.identity == identity:
                    if self.status(project) != "available":
                        raise MutationError("Checkout has moved. Relink the registered project to its new location.", 409)
                    return project, False
                if project.root == root:
                    if project.identity.device_number_changed(identity):
                        raise MutationError("Use Verify checkout in Settings to keep the existing registration.", 409)
                    raise MutationError("Checkout identity changed. Unregister it before registering again.", 409)
            project = Project(uuid4(), root, identity, name, harnesses)
            projects[project.id] = project
            self._save(projects)
            return project, True

    def _verify_candidate(self, path: str) -> tuple[Path, CheckoutIdentity]:
        try:
            candidate = Path(path)
            if not candidate.is_absolute():
                raise ValueError
            root = candidate.resolve(strict=True)
            with open_directory(root) as fd:
                identity = _checkout_identity(root, fd)
            if any(
                ancestor in {identity.root, identity.git_dir}
                for ancestor in _ancestor_identities(self._path.parent)
            ):
                raise MutationError("A project cannot contain the machine-local registry.", 422)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            raise MutationError("Expected an accessible, verified Git checkout root.", 422) from None
        return root, identity

    def relink(self, project_id: UUID, path: str, *, device_change_review: str | None = None) -> Project:
        self.get(project_id)
        with self._edit() as projects:
            project = self._require(projects, project_id)
            root, identity = self._verify_candidate(path)
            if any(
                other.id != project_id and (other.root == root or other.identity.root == identity.root)
                for other in projects.values()
            ):
                raise MutationError("That checkout location belongs to another registered project.", 409)
            if device_change_review is not None:
                if (
                    root != project.root or not project.identity.device_number_changed(identity)
                    or self.device_change_review(project, identity) != device_change_review
                ):
                    raise self._stale_device_review()
                self._require_verifiable_recovery(project, identity)
                # Journal inspection may take time. Recheck the path immediately before persisting.
                if self.inspect_status(project) != ("device_changed", identity):
                    raise self._stale_device_review()
            else:
                if project.identity != identity:
                    raise MutationError("Select the original Git checkout at its new location.", 409)
                if root == project.root:
                    return project
                if self.status(project) == "available":
                    raise MutationError("The registered checkout is still available at its current location.", 409)
            updated = replace(project, root=root, identity=identity, location_revision=project.location_revision + 1)
            projects[project_id] = updated
            self._save(projects)
            return updated

    @staticmethod
    def _stale_device_review() -> MutationError:
        return MutationError(
            "The checkout changed since you reviewed it. Close this dialog and review it again in Settings.",
            409, code="stale_preview",
        )

    def _require_verifiable_recovery(self, project: Project, identity: CheckoutIdentity) -> None:
        # Only safely verified completed journals may be ignored; never alter retained files.
        from .publication_storage import PublicationStorage

        try:
            pending = PublicationStorage(self._path.parent).pending(project.id, project.root, identity.root)
        except (MutationError, OSError, ValueError):
            pending = None
        if pending != ():
            raise MutationError(
                "Retained project transactions need manual review before verification. Do not unregister or delete backups.",
                409, code="recovery_required",
            )

    def update(self, project_id: UUID, name: str | None, enabled_harnesses: tuple[str, ...] | None) -> Project:
        harnesses = _enabled_harnesses(enabled_harnesses) if enabled_harnesses is not None else None
        # Avoid creating the local registry directory for an unknown project.
        self.get(project_id)
        with self._edit() as projects:
            project = self._require(projects, project_id)
            updated = replace(
                project, name=project.name if name is None else name,
                enabled_harnesses=project.enabled_harnesses if harnesses is None else harnesses,
            )
            if updated != project:
                projects[project_id] = updated
                self._save(projects)
            return updated

    def unregister(self, project_id: UUID) -> None:
        self.get(project_id)
        with self._edit() as projects:
            self._require(projects, project_id)
            del projects[project_id]
            self._save(projects)

    @staticmethod
    def device_change_review(project: Project, candidate: CheckoutIdentity) -> str:
        return sha256(repr((project, candidate)).encode("utf-8")).hexdigest()

    def status(self, project: Project) -> RootStatus:
        return self.inspect_status(project)[0]

    def inspect_status(self, project: Project) -> tuple[RootStatus, CheckoutIdentity | None]:
        try:
            with open_directory(project.root) as fd:
                root = FileIdentity.from_stat(os.fstat(fd))
                device_changed = root.device != project.identity.root.device
                if root != replace(project.identity.root, device=root.device):
                    return "replaced", None
                try:
                    marker = FileIdentity.from_stat(os.stat(".git", dir_fd=fd, follow_symlinks=False))
                    expected_marker = replace(project.identity.marker, device=root.device) if device_changed else project.identity.marker
                    if marker != expected_marker:
                        return "replaced", None
                    current = _checkout_identity(project.root, fd)
                    if current == project.identity:
                        return "available", None
                    if project.identity.device_number_changed(current):
                        return "device_changed", current
                    return "replaced", None
                except FileNotFoundError:
                    return "replaced", None
        except FileNotFoundError:
            return "missing", None
        except NotADirectoryError:
            return "replaced", None
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            return "unavailable", None

    @contextmanager
    def open_checkout(self, project_id: UUID, harness: ProjectHarness, family: ProjectFamily) -> Iterator[int]:
        """Revalidate the registered identity and lend B a verified checkout root fd."""
        project = self.get(project_id)
        if not any(entry.harness == harness and entry.family == family for entry in PROJECT_CAPABILITIES):
            raise MutationError("That harness and family have no project target.", 422)
        if harness not in project.enabled_harnesses:
            raise MutationError("That harness is disabled for this project.", 422)
        with self.open_registered_checkout(project) as fd:
            yield fd

    @contextmanager
    def open_registered_checkout(self, project: Project) -> Iterator[int]:
        """Verify an existing project snapshot without requiring an enabled harness."""
        with ExitStack() as stack:
            try:
                fd = stack.enter_context(open_directory(project.root))
                identity = _checkout_identity(project.root, fd)
                if identity != project.identity or self.get(project.id) != project:
                    raise ValueError
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                raise MutationError("The registered checkout is missing, replaced, or unavailable.", 409) from None
            yield fd
