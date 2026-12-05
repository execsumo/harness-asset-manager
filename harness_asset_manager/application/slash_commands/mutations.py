from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Iterable, get_args

from harness_asset_manager.atomic_files import atomic_write_text, file_lock
from harness_asset_manager.errors import MutationError

from .codecs import render_slash_command
from .executor import SlashCommandSyncExecutor
from .models import SlashCommand, SlashReviewAction, SlashTarget, SlashTargetId
from .planner import SlashCommandPlanner
from .queries import SlashCommandQueryService
from .read_models import SlashCommandReadModelService
from .review_resolver import SlashCommandReviewResolver
from .store import SlashCommandStore, validate_command_name
from .sync_state import SlashCommandSyncRecord, SlashCommandSyncStateStore, hash_file
from .targets import default_target_ids, target_by_id

if TYPE_CHECKING:
    from harness_asset_manager.application.asset_tags import AssetTagService


class SlashCommandMutationService:
    def __init__(
        self,
        store: SlashCommandStore,
        sync_state: SlashCommandSyncStateStore,
        queries: SlashCommandQueryService,
        read_models: SlashCommandReadModelService,
        planner: SlashCommandPlanner,
        resolve_targets: Callable[[], tuple[SlashTarget, ...]],
        asset_tags: AssetTagService | None = None,
        resolve_all_targets: Callable[[], tuple[SlashTarget, ...]] | None = None,
    ) -> None:
        self.store = store
        self.sync_state = sync_state
        self.queries = queries
        self.read_models = read_models
        self.planner = planner
        self.resolve_targets = resolve_targets
        self.resolve_all_targets = resolve_all_targets
        self.asset_tags = asset_tags
        self.path_policy = planner.path_policy
        self.sync_executor = SlashCommandSyncExecutor(sync_state, planner, self.path_policy)
        self.review_resolver = SlashCommandReviewResolver(store, sync_state, queries, self.path_policy)

    def set_tags(self, name: str, tags: Iterable[str]) -> dict[str, object]:
        canonical_key: str | None = None
        try:
            command = self.store.get_command(name)
            if command is not None:
                canonical_key = command.name
        except Exception:
            pass
        if canonical_key is None:
            commands_payload = self.queries.list_commands()
            for review in commands_payload.get("reviewCommands", []):
                if isinstance(review, dict) and (review.get("reviewRef") == name or review.get("name") == name):
                    canonical_key = review.get("reviewRef") or name
                    break
        if canonical_key is None:
            raise MutationError(f"unknown slash command: {name}", status=404, code="slash_command_not_found")
        if self.asset_tags is None:
            raise MutationError("asset tag service is not configured", status=500)
        updated_tags = self.asset_tags.set_tags("slash_commands", canonical_key, tags)
        return {"tags": updated_tags}

    def set_archived(self, name: str, *, archived: bool) -> dict[str, bool]:
        if self.store.get_command(name) is None:
            reviews = self.read_models.list_commands().get("reviewCommands", [])
            if any(row.get("name") == name or row.get("reviewRef") == name for row in reviews):
                raise MutationError("only managed slash commands can be archived", status=400)
            raise MutationError(f"unknown slash command: {name}", status=404)
        archive = self.queries.archive
        if archive is None:
            raise MutationError("archive service is not configured", status=500)
        if archive.is_archived("slash_commands", name) == archived:
            return {"ok": True}
        if archived:
            records = self.sync_state.load().get(name, {})
            targets = self.resolve_all_targets() if self.resolve_all_targets else self.resolve_targets()
            if set(records) - {target.id for target in targets}:
                raise MutationError("cannot verify all recorded bindings", status=409)
            if any(record.path.exists() and not record.content_hash for record in records.values()):
                raise MutationError("cannot verify a recorded binding", status=409)
            removed = self.sync_executor.remove_tracked_outputs(records, targets)
            if not removed["ok"]:
                raise MutationError("cannot safely remove slash command bindings", status=409)
            self.sync_state.remove_command(name)
        archive.set_archived("slash_commands", name, archived=archived)
        return {"ok": True}

    def create_command(
        self,
        *,
        name: str,
        description: str,
        prompt: str,
        targets: list[str] | None = None,
    ) -> dict[str, object]:
        command = self.store.create_command(SlashCommand(name=name, description=description, prompt=prompt))
        sync = self.sync_command(command.name, targets=targets)
        payload = self.queries.get_command(command.name)
        return {"ok": sync["ok"], "command": payload, "sync": sync["sync"]}

    def update_command(
        self,
        name: str,
        *,
        description: str,
        prompt: str,
        targets: list[str] | None = None,
        preserve_targets: bool = False,
        metadata: list[dict[str, str]] | list[tuple[str, str]] | tuple[tuple[str, str], ...] | list[str] | tuple[str, ...] | None = None,
    ) -> dict[str, object]:
        if preserve_targets and targets is not None:
            raise MutationError("preserveTargets cannot be combined with explicit targets", status=400)
        with file_lock(self.sync_state.publication_lock_path):
            if self.queries.archive and self.queries.archive.is_archived("slash_commands", name):
                raise MutationError("unarchive the slash command before updating it", status=409)
            self.store.update_command(name, description=description, prompt=prompt, metadata=metadata)
            sync = self._sync_command(name, targets=targets, preserve_targets=preserve_targets)
        payload = self.queries.get_command(name, snapshot=preserve_targets)
        return {"ok": sync["ok"], "command": payload, "sync": sync["sync"]}

    def sync_command(self, name: str, *, targets: list[str] | None = None) -> dict[str, object]:
        with file_lock(self.sync_state.publication_lock_path):
            return self._sync_command(name, targets=targets)

    def _sync_command(
        self, name: str, *, targets: list[str] | None, preserve_targets: bool = False,
    ) -> dict[str, object]:
        resolved_targets = self.resolve_targets()
        command = self.store.require_command(name)
        if self.queries.archive and self.queries.archive.is_archived("slash_commands", name):
            raise MutationError("unarchive the slash command before enabling it", status=409)
        selected = None if preserve_targets else self._selected_targets(targets, resolved_targets)
        return self.sync_executor.sync_command(command, selected, resolved_targets)

    def delete_command(self, name: str) -> dict[str, object]:
        resolved_targets = self.resolve_targets()
        validate_command_name(name)
        self.store.require_command(name)
        records = self.sync_state.load().get(name, {})
        removed = self.sync_executor.remove_tracked_outputs(records, resolved_targets)
        if not removed["ok"]:
            return removed

        self.store.delete_command(name)
        self.sync_state.remove_command(name)
        if self.queries.archive:
            self.queries.archive.set_archived("slash_commands", name, archived=False)
        if self.asset_tags is not None:
            self.asset_tags.try_delete_tags_for_ref("slash_commands", name)
        return {"ok": True, "sync": removed["sync"]}

    def unmanage_command(self, name: str) -> dict[str, object]:
        validate_command_name(name)
        command = self.store.get_command(name)
        if command is None:
            raise MutationError(f"slash command not found: {name}", status=404)

        all_targets = self.resolve_all_targets() if self.resolve_all_targets is not None else self.resolve_targets()
        enabled_targets = self.resolve_targets()
        enabled_target_ids = {t.id for t in enabled_targets}

        records = self.sync_state.load().get(name, {})

        disabled_target_labels: list[str] = []
        for target_id in records:
            if target_id not in enabled_target_ids:
                t = next((candidate for candidate in all_targets if candidate.id == target_id), None)
                disabled_target_labels.append(t.label if t else target_id)

        if disabled_target_labels:
            raise MutationError(
                f"cannot stop managing while disabled harnesses still have bindings: {', '.join(sorted(disabled_target_labels))}; re-enable support or clean them manually",
                status=409,
            )

        bound_enabled_targets = [t for t in enabled_targets if t.id in records]
        if not bound_enabled_targets:
            raise MutationError("turn on at least one harness before stopping management", status=400)

        for target in bound_enabled_targets:
            path = self.path_policy.output_path(target, command.name)
            rendered = render_slash_command(command, target.render_format)
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(path, rendered, follow_symlinks=True)

        self.store.delete_command(name)
        self.sync_state.remove_command(name)
        return {"ok": True}

    def import_unmanaged_command(self, *, target: str, name: str) -> dict[str, object]:
        resolved_targets = self.resolve_targets()
        selected_target = self._require_target(target, resolved_targets)
        return self.review_resolver.import_unmanaged_command(selected_target, name)

    def auto_adopt_unmanaged(
        self,
        *,
        name: str,
        observations: list[tuple[SlashTarget, SlashCommand]],
    ) -> None:
        """Register equivalent unmanaged files without rewriting their contents."""
        validate_command_name(name)
        if self.store.get_command(name) is not None:
            raise MutationError(f"slash command already exists: {name}", status=409)
        if not observations:
            raise MutationError("no unmanaged slash command observations", status=400)
        for target, _command in observations:
            path = self.path_policy.output_path(target, name)
            if not path.is_file():
                raise MutationError(f"slash command file not found: {path}", status=404)
        _first_target, first_command = observations[0]
        self.store.create_command(first_command)
        for target, _command in observations:
            path = self.path_policy.output_path(target, name)
            self.sync_state.add_target(
                name,
                SlashCommandSyncRecord(
                    target=target.id,
                    path=path,
                    content_hash=hash_file(path),
                    render_format=target.render_format,
                ),
            )

    def resolve_review_command(
        self,
        *,
        target: str,
        name: str,
        action: SlashReviewAction,
    ) -> dict[str, object]:
        resolved_targets = self.resolve_targets()
        selected_target = self._require_target(target, resolved_targets)
        return self.review_resolver.resolve_review_command(target=selected_target, name=name, action=action)

    def _selected_targets(self, targets: list[str] | None, resolved_targets: tuple[SlashTarget, ...]) -> tuple[SlashTarget, ...]:
        target_ids = targets if targets is not None else list(default_target_ids(resolved_targets))
        selected: list[SlashTarget] = []
        seen: set[str] = set()
        for target_id in target_ids:
            if target_id in seen:
                continue
            target = self._require_target(target_id, resolved_targets)
            selected.append(target)
            seen.add(target_id)
        return tuple(selected)

    def _require_target(self, target_id: str, resolved_targets: tuple[SlashTarget, ...]) -> SlashTarget:
        target = target_by_id(resolved_targets, target_id)
        if target is not None:
            return target
        # Resolved targets already exclude harnesses disabled in Settings, so a
        # target that is a real slash-command harness yet missing here is disabled,
        # not unknown. Report it the way MCP, hooks, permissions, and skills do.
        if target_id in get_args(SlashTargetId):
            raise MutationError(f"harness support is disabled: {target_id}", status=400)
        raise MutationError(f"unknown slash command target: {target_id}", status=400)


__all__ = ["SlashCommandMutationService"]
