"""Machine-local state: what it consists of, and moving it out of the asset store.

Releases up to 0.7.x kept the API token, logs, journals and the store pointer inside
``~/.harnessam`` beside the assets (and project records in ``~/.harnessam-local``).
"""

from __future__ import annotations

import shutil
from pathlib import Path

from .atomic_files import file_lock

CONFIG_NAMES = ("store.json",)
STATE_NAMES = (
    "api-token",
    "runtime.json",
    "server.log",
    "audit.log",
    "agents-audit.json",
    "bootstrap_dismissal.json",
    "marketplace",
    "agents/conflicts",
)
_STALE_LOCKS = (
    "store.lock",
    "store-relocate.lock",
    "audit.log.lock",
    "auto-adopt.lock",
    "agents-reconcile.lock",
    ".migration.lock",
)
# Top-level names that never belong to the store when the two share a directory.
DEVICE_LOCAL_NAMES = frozenset(
    (*CONFIG_NAMES, *(name for name in STATE_NAMES if "/" not in name), *_STALE_LOCKS)
)


def migrate_machine_state(
    legacy_dir: Path, *, config_dir: Path, state_dir: Path, move_state: bool
) -> None:
    """Move state left in ``legacy_dir`` to its own directory. Never overwrites."""
    pending: list[tuple[Path, Path]] = []
    if _distinct(legacy_dir, config_dir):
        pending += [(legacy_dir / name, config_dir / name) for name in CONFIG_NAMES]
    records = legacy_dir.with_name(legacy_dir.name + "-local")
    if move_state and _distinct(legacy_dir, state_dir):
        pending += [(legacy_dir / name, state_dir / name) for name in STATE_NAMES]
        if records.is_dir() and not records.is_symlink():
            pending += [(entry, state_dir / entry.name) for entry in records.iterdir()]
    pending = [(source, target) for source, target in pending if source.exists()]
    if not pending:
        return
    try:
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with file_lock(state_dir / "state-migration.lock"):
            for source, target in pending:
                _move_without_overwrite(source, target)
            for name in _STALE_LOCKS:
                (legacy_dir / name).unlink(missing_ok=True)
            for directory in (records, legacy_dir / "agents" / "conflicts"):
                _rmdir_if_empty(directory)
    except OSError:
        pass  # Retried on the next launch; nothing has been deleted.


def remove_if_vacated(directory: Path, *, keep: Path) -> None:
    """Remove a former store directory holding only empty folders and our ``.gitignore``."""
    if not directory.is_dir() or directory.is_symlink() or not _distinct(directory, keep):
        return
    try:
        for name in ("skills", "agents"):
            _rmdir_if_empty(directory / name)
        if [entry.name for entry in directory.iterdir()] == [".gitignore"]:
            (directory / ".gitignore").unlink()
        _rmdir_if_empty(directory)
    except OSError:
        pass


def _distinct(first: Path, second: Path) -> bool:
    return first.resolve(strict=False) != second.resolve(strict=False)


def _move_without_overwrite(source: Path, target: Path) -> None:
    if not source.exists():
        return
    if not target.exists() and not target.is_symlink():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
    elif source.is_dir() and target.is_dir() and not source.is_symlink():
        for entry in source.iterdir():
            _move_without_overwrite(entry, target / entry.name)
        _rmdir_if_empty(source)


def _rmdir_if_empty(directory: Path) -> None:
    if directory.is_dir() and not directory.is_symlink() and not any(directory.iterdir()):
        directory.rmdir()
