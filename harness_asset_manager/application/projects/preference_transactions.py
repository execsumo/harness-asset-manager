"""Compose preference writes with a root-scoped guarded publication journal."""
from __future__ import annotations

import stat
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import UUID

from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import PROJECT_CAPABILITIES

from .contracts import ObjectExpectation, RevisionFile
from .git_portability import GitCandidate
from .registry import FileIdentity

if TYPE_CHECKING:
    from .filesystem import Write

CLAUDE_PREFERENCES = next(
    entry for entry in PROJECT_CAPABILITIES if (entry.harness, entry.family) == ("claude", "configs")
)
SETTINGS_PATH = PurePosixPath(CLAUDE_PREFERENCES.path_template)
_SETTINGS_TARGETS = frozenset({SETTINGS_PATH, SETTINGS_PATH.parent})


class PreferenceJournal(Protocol):
    def apply(
        self, writes: tuple[Write, ...], *, before_publish: Callable[[PurePosixPath], None],
        purpose: Literal["copy_preferences"],
    ) -> UUID:
        """Call the guard after durable intent, under lock, just before each guarded publication.

        A raised guard must prevent that publication and surface recovery_required
        if the intent is retained. Verify staged and displaced identity, bytes, and
        mode using the journal's guarded publication rules.
        """
        ...

    def recover(
        self, transaction_id: UUID, *, confirm_published: frozenset[PurePosixPath],
        purpose: Literal["copy_preferences"],
    ) -> None:
        """Under lock, require a matching durable purpose, one allowed target and a full prefix.

        Sync and complete a matching intent. Refuse any intent that would still
        need a target rename, even when the old and staged bytes match.
        Generic replay must enforce this restriction for this purpose too.
        """
        ...


@dataclass(frozen=True)
class PreferenceTarget:
    project_id: UUID | None
    root: Path
    root_identity: FileIdentity
    parent_identity: FileIdentity | None
    expected: ObjectExpectation | None
    expected_mode: int | None


class PreferenceTransactions:
    """Adapt the settings target to a journal write without widening its scope.

    The factory supplies verified, private same-device storage and a shared
    journal lock for writers to each root. Project portability verification
    receives the exact destination candidate and may reject it with MutationError.
    """

    def __init__(
        self,
        journal_for: Callable[[UUID | None, Path, FileIdentity], PreferenceJournal],
        *,
        verify_project: Callable[[UUID, Path, GitCandidate], None],
        lock_user_settings: Callable[[Path, FileIdentity], AbstractContextManager[None]] | None = None,
    ) -> None:
        self._journal_for = journal_for
        self._verify_project = verify_project
        self._lock_user_settings = lock_user_settings

    def verify_candidate(self, target: PreferenceTarget, content: bytes) -> None:
        if target.project_id is not None:
            executable = bool((target.expected_mode or 0) & stat.S_IXUSR)
            self._verify_project(target.project_id, target.root, GitCandidate(SETTINGS_PATH, content, executable))

    def apply(self, target: PreferenceTarget, content: bytes, *, revalidate: Callable[[], None]) -> UUID:
        # The native writer is optional on platforms that can only read preferences.
        from .filesystem import Write

        if target.parent_identity is None:
            write = Write(
                SETTINGS_PATH.parent, target.root_identity, None,
                (RevisionFile(SETTINGS_PATH.name, content, False),), mode=0o700,
            )
        else:
            mode = target.expected_mode
            if mode is not None and (mode & ~0o777 or (mode & 0o400) == 0):
                raise MutationError("The settings file mode cannot be preserved.", 422)
            write = Write(
                SETTINGS_PATH, target.parent_identity, target.expected, content,
                mode=mode, expected_mode=mode,
            )

        def before_publish(path: PurePosixPath) -> None:
            if path != write.path:
                raise MutationError("The publication target changed.", 409, code="stale_preview")
            try:
                self.verify_candidate(target, content)
                revalidate()
            except MutationError:
                raise
            except Exception:
                raise MutationError("Settings could not be safely revalidated.", 503) from None

        # Reject a known Git policy violation before allocating a transaction.
        # Recheck with the same candidate under the publication lock.
        self.verify_candidate(target, content)
        # An absent settings directory is itself the exclusive create target.
        # A native writer must create that directory before taking its file lock.
        lock = (
            self._lock_user_settings(target.root / SETTINGS_PATH, target.parent_identity)
            if target.project_id is None and target.parent_identity is not None and self._lock_user_settings is not None
            else nullcontext()
        )
        with lock:
            journal = self._journal_for(target.project_id, target.root, target.root_identity)
            return journal.apply((write,), before_publish=before_publish, purpose="copy_preferences")

    def confirm_published(
        self, project_id: UUID | None, root: Path, root_identity: FileIdentity, transaction_id: UUID,
    ) -> None:
        """Finalize a known published preference transaction from trusted local code.

        Preview authority and the source stamp live in memory, so restart
        recovery must never publish a still-staged preference candidate.
        """
        journal = self._journal_for(project_id, root, root_identity)
        journal.recover(transaction_id, confirm_published=_SETTINGS_TARGETS, purpose="copy_preferences")
