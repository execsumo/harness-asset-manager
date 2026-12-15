import { tagIdentity } from "../../../components/tags/tag-identity";
import { useSharedTagCounts } from "../../../components/tags/useSharedTagCounts";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Plus } from "lucide-react";
import { useSearchParams } from "react-router-dom";

import { useBulkAdoption } from "../../../components/BulkAdoptionDialog";
import { BulkActionBar, type BulkHarnessState } from "../../../components/BulkActionBar";
import { ArchiveBulkAction } from "../../../components/ArchiveBulkAction";
import { ConfirmActionDialog } from "../../../components/ConfirmActionDialog";
import { ErrorBanner } from "../../../components/ErrorBanner";
import { FilterBar } from "../../../components/FilterBar";
import { HarnessFilterChip } from "../../../components/HarnessFilterChip";
import { LoadingSpinner } from "../../../components/LoadingSpinner";
import { PageHeader } from "../../../components/PageHeader";
import { SelectionMenu } from "../../../components/ui/SelectionMenu";
import { TagFilterBar } from "../../../components/tags/TagFilterBar";
import { useCommonCopy } from "../../../i18n";
import { SlashCommandFormDialog } from "../components/SlashCommandFormDialog";
import { SlashCommandMatrix } from "../components/SlashCommandMatrix";
import { SlashCommandDetailSheet } from "../components/detail/SlashCommandDetailSheet";
import { SlashCommandReviewDetailSheet } from "../components/detail/SlashCommandReviewDetailSheet";
import { useSlashCommandsCopy } from "../i18n";
import {
  extractSlashCommandTagCounts,
  filterSlashCommandEntries,
  primaryReviewAction,
  slashCommandStatusCounts,
  syncedTargetIds,
  type SlashCommandsStatusFilter,
} from "../model/selectors";
import { useSlashCommandsController } from "../model/useSlashCommandsController";
import type { SlashTargetId } from "../api/types";
import { useSetSlashCommandArchivedMutation, useSetSlashCommandTagsMutation } from "../api/queries";
import { ProjectBulkActions, useProjectBulkSelection, useProjectColumns } from "../../projects/public";

const STATUS_LABELS: Record<SlashCommandsStatusFilter, string> = {
  all: "All",
  untracked: "Untracked",
  archived: "Archived",
};

export default function SlashCommandsPage() {
  const controller = useSlashCommandsController();
  const copy = useSlashCommandsCopy();
  const common = useCommonCopy();
  const [searchParams, setSearchParams] = useSearchParams();
  const [search, setSearch] = useState("");
  const [selectedRefs, setSelectedRefs] = useState<ReadonlySet<string>>(() => new Set());
  const [addDialogOpen, setAddDialogOpen] = useState(false);
  const setTagsMutation = useSetSlashCommandTagsMutation();
  const archiveMutation = useSetSlashCommandArchivedMutation();

  const statusParam = searchParams.get("status");
  const statusFilter: SlashCommandsStatusFilter = statusParam === "untracked" || statusParam === "archived" ? statusParam : "all";
  const setStatusFilter = useCallback(
    (next: SlashCommandsStatusFilter) => {
      const params = new URLSearchParams(searchParams);
      if (next === "all") params.delete("status");
      else params.set("status", next);
      setSearchParams(params, { replace: true });
    },
    [searchParams, setSearchParams],
  );

  // URL-backed harness deep-link filter (from Overview coverage cells).
  const harnessParam = searchParams.get("harness");
  const clearHarnessFilter = useCallback(() => {
    const params = new URLSearchParams(searchParams);
    params.delete("harness");
    setSearchParams(params, { replace: true });
  }, [searchParams, setSearchParams]);

  // URL-backed tag filters (?tag=)
  const selectedTags = useMemo(() => searchParams.getAll("tag"), [searchParams]);
  const localTagCounts = useMemo(
    () => extractSlashCommandTagCounts(controller.data),
    [controller.data],
  );
  const knownTags = useSharedTagCounts(localTagCounts);
  const knownTagNames = useMemo(() => knownTags.map((t) => t.tag), [knownTags]);

  const toggleTagFilter = useCallback(
    (tagToToggle: string) => {
      const params = new URLSearchParams(searchParams);
      const current = params.getAll("tag");
      const normalizedToggle = tagIdentity(tagToToggle);
      params.delete("tag");
      let found = false;
      for (const t of current) {
        if (tagIdentity(t) === normalizedToggle) {
          found = true;
        } else {
          params.append("tag", t);
        }
      }
      if (!found) {
        params.append("tag", tagToToggle);
      }
      setSearchParams(params, { replace: true });
    },
    [searchParams, setSearchParams],
  );

  const clearTagFilters = useCallback(() => {
    const params = new URLSearchParams(searchParams);
    params.delete("tag");
    setSearchParams(params, { replace: true });
  }, [searchParams, setSearchParams]);

  const starredFilterActive = selectedTags.some((t) => tagIdentity(t) === "starred");
  const onToggleStarredFilter = useCallback(() => {
    toggleTagFilter("starred");
  }, [toggleTagFilter]);

  const handleToggleStar = useCallback(
    async (name: string) => {
      const cmd = controller.data?.commands.find((c) => c.name === name);
      const reviewCmd = !cmd ? controller.data?.reviewCommands.find((r) => r.reviewRef === name || r.name === name) : null;
      if (!cmd && !reviewCmd) return;
      const currentTags = cmd?.tags || reviewCmd?.tags || [];
      const isStarred = currentTags.some((t) => tagIdentity(t) === "starred");
      const nextTags = isStarred
        ? currentTags.filter((t) => tagIdentity(t) !== "starred")
        : ["starred", ...currentTags.filter((t) => tagIdentity(t) !== "starred")];
      try {
        await setTagsMutation.mutateAsync({ name, tags: nextTags });
      } catch (err) {
        controller.setActionError(err instanceof Error ? err.message : "Failed to toggle star.");
      }
    },
    [controller, setTagsMutation],
  );

  const entries = useMemo(
    () => filterSlashCommandEntries(controller.entries, search, statusFilter, harnessParam, selectedTags),
    [controller.entries, search, statusFilter, harnessParam, selectedTags],
  );
  const counts = useMemo(() => slashCommandStatusCounts(controller.entries), [controller.entries]);
  const hasData = controller.entries.length > 0;
  const filtersActive = search !== "" || statusFilter !== "all" || harnessParam != null || selectedTags.length > 0;
  const projectColumns = useProjectColumns("slash_commands");
  const userCommandNames = useMemo(
    () => new Set(controller.entries.map((entry) => (entry.kind === "managed" ? entry.command.name : entry.review.name))),
    [controller.entries],
  );
  // Without the User list, every project command would look project-only.
  const projectOnly = controller.query.isSuccess ? projectColumns.projectOnly(
    userCommandNames, search, statusFilter !== "all" || harnessParam != null || selectedTags.length > 0,
  ) : [];
  const projectBulk = useProjectBulkSelection(projectColumns, projectOnly);

  useEffect(() => {
    setSelectedRefs((current) => {
      const visible = new Set(entries.map((entry) => entry.id));
      let changed = false;
      const next = new Set<string>();
      for (const ref of current) {
        if (visible.has(ref)) next.add(ref);
        else changed = true;
      }
      return changed ? next : current;
    });
  }, [entries]);

  const clearFilters = useCallback(() => {
    setSearch("");
    const params = new URLSearchParams(searchParams);
    params.delete("status");
    params.delete("harness");
    params.delete("tag");
    setSearchParams(params, { replace: true });
  }, [searchParams, setSearchParams]);

  const bulkAdoption = useBulkAdoption("slash command", "slash commands");
  function removeAdopted(ids: ReadonlySet<string>) {
    setSelectedRefs((current) => new Set([...current].filter((id) => !ids.has(id))));
  }

  function handleAdoptSelected(trigger: HTMLElement) {
    const items = entries.flatMap((entry) => entry.kind === "unmanaged" && selectedRefs.has(entry.id)
      && primaryReviewAction(entry.review) === "import"
      ? [{ id: entry.id, label: entry.review.name, row: entry.review }] : []);
    void bulkAdoption.start(trigger, items, async ({ row }) => {
      await controller.handleReviewAction(row, "import", false);
    }, removeAdopted);
  }

  const selectedCount = selectedRefs.size;
  const selectedManagedEntries = useMemo(
    () => entries
      .filter((entry): entry is Extract<typeof entry, { kind: "managed" }> => entry.kind === "managed" && selectedRefs.has(entry.id)),
    [entries, selectedRefs],
  );
  const selectedManagedNames = useMemo(
    () => selectedManagedEntries.map((entry) => entry.command.name),
    [selectedManagedEntries],
  );
  const selectedManagedCount = selectedManagedEntries.length;
  const handleBulkEnableAll = useCallback(async (): Promise<void> => {
    await controller.handleBulkEnableAll(selectedManagedNames);
  }, [controller, selectedManagedNames]);
  const handleBulkDisableAll = useCallback(async (): Promise<void> => {
    await controller.handleBulkDisableAll(selectedManagedNames);
  }, [controller, selectedManagedNames]);
  const handleBulkEnableHarness = useCallback(async (harness: SlashTargetId): Promise<void> => {
    await controller.handleBulkEnableHarness(harness, selectedManagedNames);
  }, [controller, selectedManagedNames]);
  const handleBulkDisableHarness = useCallback(async (harness: SlashTargetId): Promise<void> => {
    await controller.handleBulkDisableHarness(harness, selectedManagedNames);
  }, [controller, selectedManagedNames]);
  const handleBulkDelete = useCallback(async (): Promise<void> => {
    await controller.handleBulkDelete(selectedManagedNames);
  }, [controller, selectedManagedNames]);
  const bulkHarnessOptions = controller.data?.targets
    .filter((target) => target.enabled)
    .map((target) => ({
      harness: target.id,
      label: target.label,
      state: aggregateBulkHarnessState(
        selectedManagedEntries.map((entry) => syncedTargetIds(entry.command).has(target.id)),
      ),
    }));
  const adoptableSelectedCount = useMemo(
    () =>
      entries.filter(
        (entry) =>
          entry.kind === "unmanaged" &&
          selectedRefs.has(entry.id) &&
          primaryReviewAction(entry.review) === "import",
      ).length,
    [entries, selectedRefs],
  );
  const title = statusFilter === "untracked" ? copy.review.title : copy.inUse.title;
  const subtitle = statusFilter === "untracked" ? copy.review.subtitle(counts.untracked) : copy.inUse.subtitle;

  return (
    <>
      {bulkAdoption.dialog}
      <div className="page-chrome">
        <PageHeader
          title={title}
          subtitle={subtitle}
          actions={
            <button type="button" className="action-pill action-pill--md" onClick={() => setAddDialogOpen(true)}>
              <Plus size={14} aria-hidden="true" />
              {copy.inUse.newCommand}
            </button>
          }
        />
        {hasData || projectColumns.columns.length > 0 ? (
          <>
            <FilterBar
              searchValue={search}
              onSearchChange={setSearch}
              searchPlaceholder={statusFilter === "untracked" ? copy.review.searchPlaceholder : copy.inUse.searchPlaceholder}
              searchLabel={statusFilter === "untracked" ? copy.review.searchLabel : copy.inUse.searchLabel}
              trailing={
                <>
                  {harnessParam ? (
                    <HarnessFilterChip label={harnessParam} onClear={clearHarnessFilter} />
                  ) : null}
                  <SelectionMenu
                    value={statusFilter}
                    options={(Object.keys(STATUS_LABELS) as SlashCommandsStatusFilter[]).map((value) => ({
                      value,
                      label: STATUS_LABELS[value],
                      meta: counts[value],
                    }))}
                    active={statusFilter !== "all"}
                    ariaLabel={`Filter: ${STATUS_LABELS[statusFilter]}`}
                    onChange={setStatusFilter}
                  />
                </>
              }
            />
          </>
        ) : null}
        <TagFilterBar
          tags={knownTags}
          selectedTags={selectedTags}
          onToggleTag={toggleTagFilter}
          onClearTags={clearTagFilters}
        />
      </div>

      {controller.actionError ? <ErrorBanner message={controller.actionError} onDismiss={() => controller.setActionError("")} /> : null}
      {controller.query.error ? <ErrorBanner message={controller.query.error instanceof Error ? controller.query.error.message : copy.inUse.unableToLoad} /> : null}

      {projectColumns.notices}
      {controller.query.isPending ? (
        <div className="panel-state"><LoadingSpinner label={statusFilter === "untracked" ? copy.review.loading : copy.inUse.loading} /></div>
      ) : entries.length > 0 || projectOnly.length > 0 ? (
        <SlashCommandMatrix
          projectColumns={projectColumns}
          projectOnly={projectOnly}
          projectSelection={projectBulk.selection}
          entries={entries}
          targets={controller.data?.targets ?? []}
          pendingName={controller.pendingName}
          pendingTarget={controller.pendingTarget}
          pendingReviewKey={controller.pendingReviewKey}
          checkedRefs={selectedRefs}
          onOpenManaged={controller.openDetail}
          onOpenReview={controller.openReviewDetail}
          onToggleChecked={(ref) => {
            setSelectedRefs((current) => {
              const next = new Set(current);
              if (next.has(ref)) next.delete(ref);
              else next.add(ref);
              return next;
            });
          }}
          onToggleTarget={(command, target) => { if (!command.archived) void controller.handleToggleTarget(command, target); }}
          onReviewAction={(row) => void controller.handleReviewAction(row)}
          onToggleStar={handleToggleStar}
          starredFilterActive={starredFilterActive}
          onToggleStarredFilter={onToggleStarredFilter}
        />
      ) : controller.query.isError ? null : hasData ? (
        <div className="empty-panel">
          <h3 className="empty-panel__title">{statusFilter === "untracked" ? copy.review.emptyTitle : common.status.noMatches}</h3>
          <p className="empty-panel__body">{statusFilter === "untracked" ? copy.review.emptyBody : copy.inUse.unableToLoad}</p>
          <div className="empty-panel__actions">
            <button type="button" className="action-pill action-pill--md" onClick={clearFilters} disabled={!filtersActive}>
              {common.actions.clearFilters}
            </button>
          </div>
        </div>
      ) : (
        <div className="empty-panel">
          <h3 className="empty-panel__title">No slash commands yet</h3>
          <p className="empty-panel__body">{copy.inUse.subtitle}</p>
          <div className="empty-panel__actions">
            <button type="button" className="action-pill action-pill--md action-pill--accent" onClick={() => setAddDialogOpen(true)}>
              {copy.inUse.newCommand}
            </button>
          </div>
        </div>
      )}

      {projectColumns.overlay}

      {controller.data ? (
        <SlashCommandDetailSheet
          command={controller.selectedCommand}
          knownTags={knownTagNames}
          targets={controller.data.targets}
          pendingName={controller.pendingName}
          pendingTarget={controller.pendingTarget}
          onClose={controller.closeDetail}
          onDelete={controller.setDeleteCommand}
          onToggleTarget={(command, target) => { if (!command.archived) void controller.handleToggleTarget(command, target); }}
        />
      ) : null}

      {controller.data ? (
        <SlashCommandReviewDetailSheet
          row={controller.selectedReviewRow}
          canonicalCommand={controller.selectedCanonicalCommand}
          knownTags={knownTagNames}
          targets={controller.data.targets}
          pendingKey={controller.pendingReviewKey}
          actionError={controller.actionError}
          onClose={controller.closeReviewDetail}
          onAction={controller.handleReviewAction}
        />
      ) : null}

      {controller.data ? (
        <SlashCommandFormDialog
          open={controller.formMode !== null || addDialogOpen}
          mode={controller.formMode ?? "create"}
          command={controller.editingCommand}
          targets={controller.data.targets}
          defaultTargets={controller.data.defaultTargets}
          pending={controller.formPending}
          actionError={controller.formMode === "edit" ? controller.actionError : undefined}
          onOpenChange={(open) => {
            setAddDialogOpen(open);
            if (!open) controller.closeForm();
          }}
          onSubmit={controller.handleSubmit}
        />
      ) : null}

      <ProjectBulkActions bulk={projectBulk} enabled={projectColumns.registry?.userImportWritesAvailable === true}
        userCount={selectedCount} clearUsers={() => setSelectedRefs(new Set())} />
      {!projectBulk.chosen.length && selectedCount > 0 ? (
        <BulkActionBar
          selectedCount={selectedCount}
          pending={controller.bulkPending}
          onClear={() => setSelectedRefs(new Set())}
          showHarnessActions={selectedManagedCount > 0 && statusFilter !== "archived"}
          onEnableAll={handleBulkEnableAll}
          onDisableAll={handleBulkDisableAll}
          harnessOptions={bulkHarnessOptions}
          onEnableHarness={(harness) => handleBulkEnableHarness(harness as SlashTargetId)}
          onDisableHarness={(harness) => handleBulkDisableHarness(harness as SlashTargetId)}
          onDelete={handleBulkDelete}
          showDestructiveAction={false}
          extraActions={
            <>
            <ArchiveBulkAction count={selectedManagedCount} archived={statusFilter === "archived"} pending={archiveMutation.isPending} onChange={async (archived) => { const results = await Promise.allSettled(selectedManagedNames.map((name) => archiveMutation.mutateAsync({ name, archived }))); const failed = results.filter((result) => result.status === "rejected").length; if (failed) controller.setActionError(`${failed} commands could not be updated.`); setSelectedRefs(new Set()); }} />
            {adoptableSelectedCount > 0 ? (
              <button
                type="button"
                className="bulk-bar__action"
                onClick={(event) => handleAdoptSelected(event.currentTarget)}
                disabled={bulkAdoption.pending || controller.bulkPending !== null}
              >
                {bulkAdoption.pending ? (
                  <LoadingSpinner size="sm" label="Adopting selected commands..." />
                ) : (
                  <Plus size={15} />
                )}
                {adoptableSelectedCount === selectedCount
                  ? "Adopt selected"
                  : `Adopt selected (${adoptableSelectedCount})`}
              </button>
            ) : null}
            </>
          }
          destructive={{
            actionLabel: "Delete",
            confirmTitle: "Delete selected slash commands?",
            confirmDescription: "This action cannot be undone.",
          }}
        />
      ) : null}

      <ConfirmActionDialog
        open={controller.deleteCommand !== null}
        title={copy.inUse.deleteTitle(controller.deleteCommand?.name ?? "slash command")}
        description={copy.inUse.deleteDescription}
        confirmLabel={common.actions.delete}
        pendingLabel={copy.inUse.deleting}
        isPending={controller.deletePending}
        onOpenChange={(open) => {
          if (!open) controller.setDeleteCommand(null);
        }}
        onConfirm={controller.executeDeleteCommand}
      />
    </>
  );
}

function aggregateBulkHarnessState(values: readonly boolean[]): BulkHarnessState {
  if (values.length === 0) return "mixed";
  if (values.every(Boolean)) return "all";
  if (values.every((value) => !value)) return "none";
  return "mixed";
}
