"""Device-local pointer file recording a custom Harness Asset Manager store directory."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .atomic_files import atomic_write_text, file_lock
from .portable_paths import to_portable_path

STORE_CONFIG_VERSION = 1
STORE_CONFIG_FILENAME = "store.json"

DEFAULT_STORE_GITIGNORE = """# Harness Asset Manager — local / ephemeral state
*.lock
runtime.json
server.log
audit.log
*-audit.json*
configs/*
!configs/manifest.json
agents/conflicts/
cache/
tmp/
marketplace/
.sync-conflict-*
*.sync-conflict-*
.syncthing.*
store.json

# Credentials — never commit
api-token
"""


def ensure_default_gitignore(data_dir: Path) -> None:
    """Create or patch ``.gitignore`` inside a Harness Asset Manager store."""
    gitignore_path = data_dir / ".gitignore"
    try:
        if not gitignore_path.exists():
            data_dir.mkdir(parents=True, exist_ok=True)
            gitignore_path.write_text(DEFAULT_STORE_GITIGNORE, encoding="utf-8")
            return
        # Existing stores predate the api-token exclusion above and are never
        # rewritten wholesale (a user's own edits to this file must survive an
        # upgrade), so patch just the missing line in rather than skipping it.
        existing = gitignore_path.read_text(encoding="utf-8")
        if "api-token" not in existing.splitlines():
            with gitignore_path.open("a", encoding="utf-8") as handle:
                if existing and not existing.endswith("\n"):
                    handle.write("\n")
                handle.write("\n# Credentials — never commit\napi-token\n")
    except OSError:
        pass


def expand_user_path(
    raw: str | Path,
    *,
    home: Path,
    cwd: Path | None = None,
) -> Path:
    """Expand ``~`` / relative segments against ``home`` (and optionally ``cwd``).

    Preserves symlinks (uses ``os.path.normpath``, not ``Path.resolve``) so paths stay
    human-readable and stable across symlinked directories.
    """
    raw_str = str(raw).strip()
    if not raw_str:
        raise ValueError("store path cannot be empty")
    if raw_str == "~":
        result = home
    elif raw_str.startswith("~/"):
        result = home / raw_str[2:]
    elif raw_str.startswith("~"):
        raise ValueError("tilde paths must start with '~/'")
    else:
        candidate = Path(raw_str)
        if candidate.is_absolute():
            result = candidate
        elif cwd is not None:
            result = cwd / candidate
        else:
            raise ValueError("store path must be absolute or start with '~/'")
    return Path(os.path.normpath(str(result)))


def load_configured_store_dir(config_path: Path, *, home: Path) -> Path | None:
    """Return the configured store directory from ``store.json``, or ``None``.

    Total on read: a missing, unreadable, or malformed config falls back to ``None``
    so the default store resolution remains usable.
    """
    if not config_path.is_file():
        return None
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    raw_dir = payload.get("storeDir")
    if not isinstance(raw_dir, str) or not raw_dir.strip():
        return None
    try:
        return expand_user_path(raw_dir, home=home, cwd=None)
    except ValueError:
        return None


def save_configured_store_dir(
    config_path: Path,
    store_dir: Path | None,
    *,
    home: Path,
) -> None:
    """Persist or clear the custom store location in the device-local ``store.json``."""
    if store_dir is None and not config_path.parent.exists():
        return
    with file_lock(config_path.with_suffix(".lock")):
        if store_dir is None:
            config_path.unlink(missing_ok=True)
            return
        payload = {
            "version": STORE_CONFIG_VERSION,
            "storeDir": to_portable_path(store_dir, home=home),
        }
        atomic_write_text(
            config_path,
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
        )


__all__ = [
    "DEFAULT_STORE_GITIGNORE",
    "STORE_CONFIG_FILENAME",
    "STORE_CONFIG_VERSION",
    "ensure_default_gitignore",
    "expand_user_path",
    "load_configured_store_dir",
    "save_configured_store_dir",
]
