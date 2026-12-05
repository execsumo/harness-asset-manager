from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Callable

from harness_asset_manager.application.auto_adopt import record_auto_adopt
from harness_asset_manager.application.mutation_audit import MutationAuditJournal
from harness_asset_manager.errors import MutationError

from .codecs import parse_slash_command_document
from .models import SlashCommand, SlashTarget
from .mutations import SlashCommandMutationService
from .read_models import SlashCommandReadModelService
from .sync_state import hash_file


class SlashCommandsAutoAdoptService:
    """Adopt new command files, and repair already-managed ones that drifted.

    Two distinct mechanisms behind one setting, matching how the rest of the
    family-wide 2026-08-08 auto-adoption work is gated: a single ``autoAdopt``
    toggle per family covers every safe automatic ownership change for that
    family, rather than growing a setting per mechanism.
    """

    def __init__(
        self,
        *,
        read_models: SlashCommandReadModelService,
        mutations: SlashCommandMutationService,
        is_enabled: Callable[[], bool],
        journal: MutationAuditJournal,
        default_harnesses: Callable[[], tuple[str, ...]] | None = None,
    ) -> None:
        self.read_models = read_models
        self.mutations = mutations
        self.is_enabled = is_enabled
        self.journal = journal
        self.default_harnesses = default_harnesses or (lambda: ())

    def reconcile(self) -> None:
        if not self.is_enabled():
            return
        self._adopt_unmanaged()
        self._repair_drift()

    def _adopt_unmanaged(self) -> None:
        targets = self.read_models.resolve_targets()
        target_by_id = {target.id: target for target in targets}
        rows = self.read_models.review_commands()
        grouped: dict[str, list[tuple[SlashTarget, Path, SlashCommand]]] = defaultdict(list)
        for row in rows:
            if row.get("kind") != "unmanaged" or row.get("commandExists") or row.get("error") is not None:
                continue
            target = target_by_id.get(str(row.get("target")))
            if target is None:
                continue
            try:
                path = Path(str(row["path"]))
                parsed = parse_slash_command_document(
                    str(row["name"]),
                    path.read_text(encoding="utf-8"),
                    target.render_format,
                )
            except Exception:
                continue
            grouped[str(row["name"])].append((target, path, parsed))

        for name, observations in grouped.items():
            if not observations or not _equivalent(observations):
                continue
            try:
                self.mutations.auto_adopt_unmanaged(
                    name=name,
                    observations=[(target, command) for target, _path, command in observations],
                )
                observed_targets = {target.id for target, _path, _command in observations}
                available_targets = {target.id for target in self.read_models.resolve_targets()}
                defaults = [
                    harness
                    for harness in self.default_harnesses()
                    if harness not in observed_targets and harness in available_targets
                ]
                if defaults:
                    self.mutations.sync_command(name, targets=defaults)
            except Exception as error:  # noqa: BLE001 — leave the row for review
                record_auto_adopt(
                    self.journal,
                    family="slash_commands",
                    ref=name,
                    target_paths=(str(path) for _target, path, _command in observations),
                    outcome="failed",
                    error_type=error.__class__.__name__,
                )
                continue
            record_auto_adopt(
                self.journal,
                family="slash_commands",
                ref=name,
                target_paths=(str(path) for _target, path, _command in observations),
            )

    def _repair_drift(self) -> None:
        """Find candidates for revalidation under the publication lock."""
        targets = self.read_models.resolve_targets()
        target_by_id = {target.id: target for target in targets}
        state = self.mutations.sync_state.load()
        for name, records in state.items():
            for target_id, record in records.items():
                target = target_by_id.get(target_id)
                if target is None or not record.content_hash:
                    continue
                try:
                    path = self.mutations.path_policy.tracked_path(target, record.path)
                    if not path.is_file() or hash_file(path) == record.content_hash:
                        continue
                except (MutationError, OSError):
                    continue
                try:
                    self.mutations.review_resolver.repair_drift(target=target, name=name, journal=self.journal)
                except OSError:
                    continue  # The binding remains available for manual review.


def _equivalent(observations: list[tuple[SlashTarget, Path, SlashCommand]]) -> bool:
    first = observations[0][2]
    return all(
        command.description == first.description
        and command.prompt == first.prompt
        and command.frontmatter == first.frontmatter
        for _target, _path, command in observations[1:]
    )


__all__ = ["SlashCommandsAutoAdoptService"]
