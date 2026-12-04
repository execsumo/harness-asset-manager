from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PurePosixPath
from uuid import UUID

from harness_asset_manager.harness.catalog import (
    PROJECT_CAPABILITIES,
    ProjectCapability,
    ProjectFamily,
    ProjectHarness,
)

from .contracts import RevisionFile
from .revisions import is_revision_digest, snapshot_digest

LOCKFILE_NAME = ".harnessam.lock.json"
_SCHEMA_VERSION = 1
# Match the Phase A AssetLocator slug contract.
_SLUG = re.compile(r"[a-z0-9](?:[a-z0-9_-]{0,126}[a-z0-9])?")
_ENTRY_FIELDS = {"harness", "family", "slug", "sourceId", "revision", "installedDigest"}


class LockfileError(ValueError):
    """The existing lockfile could not be interpreted safely."""


@dataclass(frozen=True)
class InstallPin:
    harness: ProjectHarness
    family: ProjectFamily
    slug: str
    source_id: UUID
    revision: str
    installed_digest: str

    def __post_init__(self) -> None:
        project_asset_path(self.harness, self.family, self.slug)
        if not isinstance(self.source_id, UUID):
            raise LockfileError("Lockfile entries require a UUID source ID.")
        if not is_revision_digest(self.revision) or not is_revision_digest(self.installed_digest):
            raise LockfileError("Lockfile entries require valid revision and installed digests.")

    @property
    def target(self) -> tuple[ProjectHarness, ProjectFamily, str]:
        return self.harness, self.family, self.slug

    @property
    def relative_path(self) -> PurePosixPath:
        return project_asset_path(*self.target)

    def matches_installed(self, files: Iterable[RevisionFile]) -> bool:
        """Verify installed bytes without requiring an origin or a cached snapshot."""
        return snapshot_digest(files) == self.installed_digest


def project_asset_path(harness: str, family: str, slug: str) -> PurePosixPath:
    capability = _asset_capability(harness, family)
    if not isinstance(slug, str) or _SLUG.fullmatch(slug) is None:
        raise LockfileError("Invalid project asset slug.")
    return PurePosixPath(capability.path_template.format(slug=slug))


def _asset_capability(harness: str, family: str) -> ProjectCapability:
    for capability in PROJECT_CAPABILITIES:
        if capability.harness == harness and capability.family == family and "{slug}" in capability.path_template:
            return capability
    raise LockfileError("Unsupported lockfile asset target.")


def encode_lockfile(installs: Iterable[InstallPin]) -> bytes:
    """Serialize pins for C2's guarded checkout writer."""
    ordered = _ordered_pins(installs)
    document = {
        "schemaVersion": _SCHEMA_VERSION,
        "installs": [
            {
                "harness": pin.harness,
                "family": pin.family,
                "slug": pin.slug,
                "sourceId": str(pin.source_id),
                "revision": pin.revision,
                "installedDigest": pin.installed_digest,
            }
            for pin in ordered
        ],
    }
    return (json.dumps(document, indent=2) + "\n").encode("utf-8")


def decode_lockfile(data: bytes) -> tuple[InstallPin, ...]:
    """Parse only v1 lockfiles. The caller retains the original bytes on failure."""
    try:
        document: object = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object)
    except LockfileError:
        raise
    except (ValueError, RecursionError):
        raise LockfileError("Invalid lockfile JSON.") from None
    if not isinstance(document, dict):
        raise LockfileError("Lockfile must be a JSON object.")
    version = document.get("schemaVersion")
    if type(version) is not int or version != _SCHEMA_VERSION:
        raise LockfileError("Unsupported lockfile schema version.")
    installs = document.get("installs")
    if document.keys() != {"schemaVersion", "installs"} or not isinstance(installs, list):
        raise LockfileError("Invalid lockfile fields.")
    return _ordered_pins(_decode_pin(entry) for entry in installs)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise LockfileError("Duplicate lockfile JSON key.")
        result[key] = value
    return result


def _decode_pin(entry: object) -> InstallPin:
    if not isinstance(entry, dict) or entry.keys() != _ENTRY_FIELDS:
        raise LockfileError("Invalid lockfile entry fields.")
    harness, family, slug = entry["harness"], entry["family"], entry["slug"]
    raw_id, revision, installed = entry["sourceId"], entry["revision"], entry["installedDigest"]
    if not (
        isinstance(harness, str) and isinstance(family, str) and isinstance(slug, str)
        and isinstance(raw_id, str) and isinstance(revision, str) and isinstance(installed, str)
    ):
        raise LockfileError("Lockfile entry fields must be strings.")
    try:
        source_id = UUID(raw_id)
    except ValueError:
        raise LockfileError("Invalid lockfile source UUID.") from None
    if raw_id.lower() != str(source_id):
        raise LockfileError("Lockfile source UUID must use hyphenated notation.")
    capability = _asset_capability(harness, family)
    return InstallPin(capability.harness, capability.family, slug, source_id, revision, installed)


def _ordered_pins(installs: Iterable[InstallPin]) -> tuple[InstallPin, ...]:
    ordered = tuple(sorted(installs, key=lambda pin: pin.target))
    if len({pin.target for pin in ordered}) != len(ordered):
        raise LockfileError("Duplicate lockfile asset target.")
    return ordered
