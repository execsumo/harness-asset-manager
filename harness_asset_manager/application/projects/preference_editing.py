"""Read and patch the allowlisted Boolean preferences in one registered checkout."""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from functools import partial
from uuid import UUID

from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import PreferenceKey

from .contracts import FileProbe
from .discovery import _open_child, _read_gitlinks, _ScanBudget, _verify_checkout_root
from .editing import (
    canonical_entry,
    check_location,
    reject_gitlink,
    require_ready,
    review_digest,
    stale_edit,
)
from .preference_transactions import (
    CLAUDE_PREFERENCES,
    SETTINGS_PATH,
    PreferenceTarget,
    PreferenceTransactions,
)
from .preferences import PreferenceChange, _patch, _probe_settings, _read_settings
from .publication_storage import PublicationStorage, verify_project_preference_candidate
from .registry import FileIdentity, Project, ProjectRegistry


@dataclass(frozen=True)
class PreferenceEdit:
    values: dict[PreferenceKey, bool]
    digest: str | None


@dataclass(frozen=True)
class _Settings:
    target: PreferenceTarget
    probe: FileProbe | None

    def review(self, project: Project) -> PreferenceEdit:
        digest = review_digest(project, SETTINGS_PATH, self.target) if self.probe is not None else None
        return PreferenceEdit(_read_settings(self.probe), digest)


class ProjectPreferenceEditing:
    def __init__(self, registry: ProjectRegistry) -> None:
        self._registry = registry

    def read(self, project_id: UUID) -> PreferenceEdit:
        project = self._registry.get(project_id)
        with self._open(project) as settings:
            return settings.review(project)

    def save(
        self, project_id: UUID, values: Mapping[str, object], expected: str | None, location_revision: int | None,
        *, storage: PublicationStorage,
    ) -> PreferenceEdit:
        allowed = CLAUDE_PREFERENCES.preference_keys
        if any(key not in allowed or type(value) is not bool for key, value in values.items()):
            raise MutationError("Expected allowlisted Boolean Claude preferences.", 422)
        project = self._registry.get(project_id)
        check_location(project, location_revision, required=expected is None)
        require_ready(storage, project)

        with self._open(project) as before:
            review = before.review(project)
            if review.digest != expected:
                raise stale_edit()
            changes = tuple(
                PreferenceChange(key, review.values.get(key), values[key] is True)
                for key in allowed if key in values and review.values.get(key) != values[key]
            )
            if not changes:
                return review
            content = _patch(before.probe, changes)

            def revalidate() -> None:
                with self._open(project) as current:
                    if current != before:
                        raise stale_edit()

            transactions = PreferenceTransactions(
                storage.journal_for,
                verify_project=partial(verify_project_preference_candidate, self._registry),
            )
            transactions.apply(before.target, content, revalidate=revalidate)
        with self._open(project) as settings:
            if settings.probe is None or settings.probe.content != content:
                raise stale_edit()
            return settings.review(project)

    @contextmanager
    def _open(self, project: Project) -> Iterator[_Settings]:
        with self._registry.open_checkout(project.id, "claude", "configs") as root, ExitStack() as stack:
            identity = FileIdentity.from_stat(os.fstat(root))
            if identity != project.identity.root:
                raise stale_edit()
            reject_gitlink(SETTINGS_PATH, _read_gitlinks(project, SETTINGS_PATH.parts[0]))
            budget = _ScanBudget()
            parent_fd = None
            if canonical_entry(root, SETTINGS_PATH.parent.name, budget):
                try:
                    parent_fd = _open_child(stack, root, SETTINGS_PATH.parent.name, identity.device)
                except OSError:
                    raise MutationError("The project settings path could not be safely read.", 422) from None
            present = parent_fd is not None and canonical_entry(parent_fd, SETTINGS_PATH.name, budget)
            parent, probe, mode = _probe_settings(root, stack)
            checked_parent = FileIdentity.from_stat(os.fstat(parent_fd)) if parent_fd is not None else None
            if checked_parent != parent or present != (probe is not None):
                raise stale_edit()
            _verify_checkout_root(project)
            if self._registry.get(project.id) != project:
                raise stale_edit()
            yield _Settings(
                PreferenceTarget(project.id, project.root, identity, parent, probe.stamp if probe else None, mode), probe,
            )
