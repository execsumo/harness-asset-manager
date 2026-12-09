import { tagIdentity } from "../../../components/tags/tag-identity";
import { useSharedTagCounts } from "../../../components/tags/useSharedTagCounts";
import { useCallback, useEffect, useMemo, useState } from "react";
import { FolderPlus, Plus } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { setSkillArchived } from "../api/client";
import { invalidateSkillsQueries } from "../api/invalidation";
import { useSearchParams } from "react-router-dom";

import { BulkActionBar, type BulkHarnessState } from "../../../components/BulkActionBar";
import { ConfirmActionDialog } from "../../../components/ConfirmActionDialog";
import { ErrorBanner } from "../../../components/ErrorBanner";
import { FilterBar } from "../../../components/FilterBar";
import { HarnessFilterChip } from "../../../components/HarnessFilterChip";
import { LoadingSpinner } from "../../../components/LoadingSpinner";
import { PageHeader } from "../../../components/PageHeader";
import { useToast } from "../../../components/Toast";
import { useCommonCopy } from "../../../i18n";
import { SelectionMenu } from "../../../components/ui/SelectionMenu";
import { CreateSkillDialog } from "../components/dialogs/CreateSkillDialog";
import { SkillDetailModal } from "../components/detail/SkillDetailModal";
import { SkillAgentFilterBar } from "../components/tags/SkillAgentFilterBar";
import { SkillTagFilterBar } from "../components/tags/SkillTagFilterBar";
import { MatrixView } from "../components/matrix/MatrixView";
import { SkillsEmptyState } from "../components/pane/SkillsEmptyState";
import { useSkillsCopy } from "../i18n";
import {
  extractSkillAgentCounts,
  sortByAgentLabel,
  extractSkillTagCounts,
  filterSkills,
  isUnlabeledSkill,
  skillsStatusCounts,
  type SkillsStatusFilter,
} from "../model/selectors";
import { useSkillsInUseSession } from "../model/session";
import { pendingToggleHarnessesForSkill } from "../model/pending";
import { useSkillsWorkspaceController } from "../model/use-skills-workspace-controller";
import { skillStatusConcept } from "../../../lib/product-language";
import { useDisplayPreferences } from "../../settings/public";
import { ProjectBulkActions, useProjectBulkSelection, skillProjectSlug, useProjectColumns } from "../../projects/public";

const EMPTY_SKILLS_ROWS: ReturnType<typeof filterSkills> = [];
const STATUS_VALUES: SkillsStatusFilter[] = ["all", "enabled", "all-harnesses", "off", "untracked", "archived"];

function isSkillsStatusFilter(value: string | null): value is SkillsStatusFilter {
  return value !== null && STATUS_VALUES.includes(value as SkillsStatusFilter);
}

export default function SkillsWorkspacePage() {
  const controller = useSkillsWorkspaceController();
  const {
    context,
    selectedSkillRef,
    isDesktopDetailOpen,
    closeSelectedSkill,
    handleManageSkill,
    handleToggleSkill,
    handleUpdateSkill,
    handleRemoveSkill,
    handleDeleteSkill,
    actionErrorMessage,
    queryErrorMessage,
    dismissActionError,
  } = controller;
  const {
    data,
    status: controllerStatus,
    isInitialLoading,
    pendingToggleKeys,
    pendingStructuralActions,
    pendingBulkAction,
    multiSelectedRefs,
    multiSelectPending,
    selectedSkillRef: selectedRef,
    onOpenSkill,
    onToggleCell,
    onToggleMultiSelect,
    onClearMultiSelect,
    onMultiSelectEnableAll,
    onMultiSelectDisableAll,
    onMultiSelectEnableHarness,
    onMultiSelectDisableHarness,
    onMultiSelectDelete,
    onMultiSelectStar,
    onMultiSelectTag,
    onMultiSelectAgent,
    attachAgentsState,
    onConfirmAttachAgents,
    onCancelAttachAgents,
    onDeleteSkill,
    onToggleStar,
    onManageAll,
    onManageSkill,
  } = context;
  const [searchParams, setSearchParams] = useSearchParams();
  const { filters, updateFilters } = useSkillsInUseSession();
  const [selectedUntrackedRefs, setSelectedUntrackedRefs] = useState<ReadonlySet<string>>(() => new Set());
  const [pendingUntrackedAction, setPendingUntrackedAction] = useState<"adopt" | "delete" | null>(null);
  const [createDialogOpen, setCreateDialogOpen] = useState(false);
  const copy = useSkillsCopy();
  const common = useCommonCopy();
  const { toast } = useToast();
  const queryClient = useQueryClient();
  const [archiveDialogOpen, setArchiveDialogOpen] = useState(false);
  const [archivePending, setArchivePending] = useState(false);

  const projectScope = searchParams.get("scope") === "project";
  const statusParam = searchParams.get("status");
  const statusFilter: SkillsStatusFilter = isSkillsStatusFilter(statusParam) ? statusParam : "all";
  const setStatusFilter = useCallback(
    (next: SkillsStatusFilter) => {
      const params = new URLSearchParams(searchParams);
      params.delete("scope");
      if (next === "all") params.delete("status");
      else params.set("status", next);
      setSearchParams(params, { replace: true });
    },
    [searchParams, setSearchParams],
  );

  // URL-backed agent filters (?agent=)
  const { showSkillAgentTags } = useDisplayPreferences();
  // With agent tags hidden in Settings, an ?agent= deep link must not filter
  // invisibly: there would be no chip to clear it with.
  const selectedAgents = useMemo(
    () => (showSkillAgentTags ? searchParams.getAll("agent") : []),
    [searchParams, showSkillAgentTags],
  );
  // Filter options: every adopted agent, with how many skills each carries.
  const filterData = useMemo(() => data ? {
    ...data,
    rows: data.rows.filter((row) => statusFilter === "archived" ? row.archived : !row.archived),
  } : null, [data, statusFilter]);
  const knownAgents = useMemo(() => extractSkillAgentCounts(filterData), [filterData]);
  // Bulk attach/detach vocabulary: every adopted agent, straight from the
  // roster rather than the row attachments, so the first attach is possible.
  const agentOptions = useMemo(() => sortByAgentLabel(data?.agentOptions ?? []), [data]);

  const toggleAgentFilter = useCallback(
    (agentRef: string) => {
      const params = new URLSearchParams(searchParams);
      params.delete("scope");
      const currentAgents = params.getAll("agent");
      const hasAgent = currentAgents.includes(agentRef);
      params.delete("agent");
      if (!hasAgent) {
        for (const a of currentAgents) {
          params.append("agent", a);
        }
        params.append("agent", agentRef);
      } else {
        for (const a of currentAgents) {
          if (a !== agentRef) {
            params.append("agent", a);
          }
        }
      }
      setSearchParams(params, { replace: true });
    },
    [searchParams, setSearchParams],
  );

  const clearAgentFilters = useCallback(() => {
    const params = new URLSearchParams(searchParams);
    params.delete("agent");
    setSearchParams(params, { replace: true });
  }, [searchParams, setSearchParams]);

  // URL-backed tag filters (?tag=)
  const selectedTags = useMemo(() => searchParams.getAll("tag"), [searchParams]);
  const unlabeled = searchParams.get("unlabeled") === "1";
  const toggleUnlabeled = () => setSearchParams((current) => {
    const next = new URLSearchParams(current);
    next.delete("scope");
    if (next.get("unlabeled") === "1") next.delete("unlabeled");
    else next.set("unlabeled", "1");
    return next;
  }, { replace: true });
  const localTagCounts = useMemo(() => extractSkillTagCounts(filterData), [filterData]);
  const knownTags = useSharedTagCounts(localTagCounts);
  const knownTagNames = useMemo(() => knownTags.map((t) => t.tag), [knownTags]);

  const toggleTagFilter = useCallback(
    (tagToToggle: string) => {
      const params = new URLSearchParams(searchParams);
      params.delete("scope");
      const currentTags = params.getAll("tag");
      const normalized = tagIdentity(tagToToggle);
      const hasTag = currentTags.some((t) => tagIdentity(t) === normalized);
      params.delete("tag");
      if (!hasTag) {
        for (const t of currentTags) {
          params.append("tag", t);
        }
        params.append("tag", tagToToggle);
      } else {
        for (const t of currentTags) {
          if (tagIdentity(t) !== normalized) {
            params.append("tag", t);
          }
        }
      }
      setSearchParams(params, { replace: true });
    },
    [searchParams, setSearchParams],
  );

  const clearTagFilters = useCallback(() => {
    const params = new URLSearchParams(searchParams);
    params.delete("tag");
    params.delete("unlabeled");
    setSearchParams(params, { replace: true });
  }, [searchParams, setSearchParams]);

  // URL-backed harness deep-link filter (from Overview coverage cells).
  const harnessParam = searchParams.get("harness");
  const clearHarnessFilter = useCallback(() => {
    const params = new URLSearchParams(searchParams);
    params.delete("harness");
    setSearchParams(params, { replace: true });
  }, [searchParams, setSearchParams]);

  const rows = useMemo(
    () =>
      filterSkills(data, {
        search: filters.search,
        status: statusFilter,
        harness: harnessParam,
        tags: selectedTags,
        unlabeled,
        agents: selectedAgents,
      }),
    [data, filters.search, statusFilter, harnessParam, selectedTags, unlabeled, selectedAgents],
  );
  const sortedRows = projectScope ? EMPTY_SKILLS_ROWS : rows;
  const counts = useMemo(() => skillsStatusCounts(data), [data]);
  const untrackedRefs = useMemo(
    () => new Set(sortedRows.filter((row) => skillStatusConcept(row.displayStatus) === "needsReview").map((row) => row.skillRef)),
    [sortedRows],
  );
  const managedCount = data?.summary.managed ?? 0;
  const untrackedCount = data?.summary.unmanaged ?? 0;
  const hasData = (data?.rows.length ?? 0) > 0;
  const isReady = controllerStatus === "ready" && Boolean(data);
  const hasActiveFilters =
    filters.search.trim() !== "" || statusFilter !== "all" || harnessParam != null || selectedTags.length > 0 || unlabeled || projectScope || selectedAgents.length > 0;

  useEffect(() => {
    setSelectedUntrackedRefs((current) => {
      let changed = false;
      const next = new Set<string>();
      for (const ref of current) {
        if (untrackedRefs.has(ref)) next.add(ref);
        else changed = true;
      }
      return changed ? next : current;
    });
  }, [untrackedRefs]);

  // Match the other inventory pages: changing filters drops managed rows that
  // are no longer represented by the matrix.
  useEffect(() => {
    const visibleManagedRefs = new Set(
      sortedRows
        .filter((row) => skillStatusConcept(row.displayStatus) === "inUse")
        .map((row) => row.skillRef),
    );
    for (const ref of multiSelectedRefs) {
      if (!visibleManagedRefs.has(ref)) onToggleMultiSelect(ref);
    }
  }, [multiSelectedRefs, onToggleMultiSelect, sortedRows]);

  const toggleChecked = useCallback(
    (skillRef: string) => {
      const row = data?.rows.find((candidate) => candidate.skillRef === skillRef);
      if (row && skillStatusConcept(row.displayStatus) === "needsReview") {
        setSelectedUntrackedRefs((current) => {
          const next = new Set(current);
          if (next.has(skillRef)) next.delete(skillRef);
          else next.add(skillRef);
          return next;
        });
      } else {
        onToggleMultiSelect(skillRef);
      }
    },
    [data, onToggleMultiSelect],
  );

  const checkedRefs = useMemo(
    () => new Set([...multiSelectedRefs, ...selectedUntrackedRefs]),
    [multiSelectedRefs, selectedUntrackedRefs],
  );

  const handleAdoptSelected = useCallback(async () => {
    const refs = sortedRows
      .filter((row) => selectedUntrackedRefs.has(row.skillRef) && row.actions.canManage)
      .map((row) => row.skillRef);
    if (refs.length === 0) return;
    setPendingUntrackedAction("adopt");
    try {
      for (const ref of refs) {
        try {
          await onManageSkill(ref);
        } catch {
          // The workspace error banner already surfaces the failure; continue with the rest.
        }
      }
      setSelectedUntrackedRefs((current) => new Set([...current].filter((ref) => !refs.includes(ref))));
    } finally {
      setPendingUntrackedAction(null);
    }
  }, [onManageSkill, selectedUntrackedRefs, sortedRows]);

  const handleDeleteSelectedUntracked = useCallback(async () => {
    const refs = sortedRows
      .filter((row) => selectedUntrackedRefs.has(row.skillRef) && row.actions.canDelete)
      .map((row) => row.skillRef);
    if (refs.length === 0) return;
    setPendingUntrackedAction("delete");
    const failed = new Set<string>();
    try {
      for (const ref of refs) {
        try {
          await onDeleteSkill(ref);
        } catch {
          failed.add(ref);
        }
      }
      setSelectedUntrackedRefs((current) => new Set([...current].filter((ref) => failed.has(ref))));
    } finally {
      setPendingUntrackedAction(null);
    }
  }, [onDeleteSkill, selectedUntrackedRefs, sortedRows]);

  const hasDeletableUntrackedSelection = useMemo(
    () => sortedRows.some((row) => selectedUntrackedRefs.has(row.skillRef) && row.actions.canDelete),
    [selectedUntrackedRefs, sortedRows],
  );
  const selectedAdoptableUntrackedCount = useMemo(
    () => sortedRows.filter((row) => selectedUntrackedRefs.has(row.skillRef) && row.actions.canManage).length,
    [selectedUntrackedRefs, sortedRows],
  );
  const selectedManagedRows = useMemo(
    () => sortedRows.filter((row) => skillStatusConcept(row.displayStatus) === "inUse" && multiSelectedRefs.has(row.skillRef)),
    [multiSelectedRefs, sortedRows],
  );
  const selectedManagedCount = selectedManagedRows.length;
  const changeSelectedArchive = async (archived: boolean) => {
    setArchivePending(true);
    try {
      const results = await Promise.allSettled(selectedManagedRows.map((row) => setSkillArchived(row.skillRef, archived)));
      await invalidateSkillsQueries(queryClient);
      const failed = results.filter((result) => result.status === "rejected").length;
      toast(failed ? `${failed} skills could not be updated.` : archived ? "Skills archived." : "Skills unarchived.");
      onClearMultiSelect();
      setArchiveDialogOpen(false);
    } finally {
      setArchivePending(false);
    }
  };
  const selectedCount = checkedRefs.size;
  const selectedDeletableCount = selectedManagedCount + (hasDeletableUntrackedSelection ?
    sortedRows.filter((row) => selectedUntrackedRefs.has(row.skillRef) && row.actions.canDelete).length : 0);
  const bulkHarnessOptions = data?.harnessColumns
    .filter((column) => column.installed)
    .map((column) => ({
      harness: column.harness,
      label: column.label,
      state: aggregateBulkHarnessState(
        selectedManagedRows.map((row) => {
          const cell = row.cells.find((candidate) => candidate.harness === column.harness);
          if (cell?.state === "enabled") return true;
          if (cell?.state === "disabled") return false;
          return null;
        }),
      ),
    }));

  const handleDeleteSelected = useCallback(async (): Promise<void> => {
    const tasks: Promise<void>[] = [];
    if (selectedManagedCount > 0) tasks.push(onMultiSelectDelete());
    if (selectedUntrackedRefs.size > 0) tasks.push(handleDeleteSelectedUntracked());
    await Promise.all(tasks);
  }, [handleDeleteSelectedUntracked, onMultiSelectDelete, selectedManagedCount, selectedUntrackedRefs.size]);

  const clearFilters = useCallback(() => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete("tag");
        next.delete("unlabeled");
        next.delete("scope");
        next.delete("agent");
        next.delete("status");
        next.delete("harness");
        return next;
      },
      { replace: true },
    );
    updateFilters({ search: "" });
  }, [setSearchParams, updateFilters]);

  const statusOptions = useMemo(
    () => STATUS_VALUES.map((value) => ({ value, label: statusLabel(copy, value), meta: counts[value] })),
    [copy, counts],
  );
  const selectedPendingToggleHarnesses = selectedSkillRef
    ? pendingToggleHarnessesForSkill(pendingToggleKeys, selectedSkillRef)
    : EMPTY_PENDING_TOGGLE_HARNESSES;

  const projectColumns = useProjectColumns("skills");
  const userSkillNames = useMemo(() => new Set((data?.rows ?? []).map(skillProjectSlug)), [data]);
  const allProjectOnly = projectColumns.projectOnly(
    userSkillNames,
    filters.search,
    statusFilter !== "all" || harnessParam != null || selectedAgents.length > 0,
  );
  const projectOnly = projectScope || (!selectedTags.length && !unlabeled) ? allProjectOnly : [];
  const unlabeledCount = filterData?.rows.filter(isUnlabeledSkill).length ?? 0;
  const projectBulk = useProjectBulkSelection(projectColumns, projectOnly);

  function toggleProjectScope() {
    projectBulk.clear();
    const next = new URLSearchParams(searchParams);
    if (projectScope) next.delete("scope");
    else {
      for (const key of ["tag", "unlabeled", "status", "harness", "agent"]) next.delete(key);
      next.set("scope", "project");
    }
    setSearchParams(next, { replace: true });
  }

  function clearUserSelection() {
    onClearMultiSelect();
    setSelectedUntrackedRefs(new Set());
  }

  return (
    <>
      {actionErrorMessage ? <ErrorBanner message={actionErrorMessage} onDismiss={dismissActionError} /> : null}
      {!actionErrorMessage && hasData && queryErrorMessage ? <ErrorBanner message={queryErrorMessage} /> : null}

      <div className="page-chrome">
        <PageHeader
          title={statusFilter === "untracked" ? copy.review.title : copy.inUse.title}
          subtitle={
            projectScope ? `${projectOnly.length} project ${projectOnly.length === 1 ? "skill" : "skills"}`
              : statusFilter === "untracked" ? copy.review.subtitle(untrackedCount)
              : copy.inUse.subtitle(managedCount + untrackedCount)
          }
          actions={
            statusFilter === "untracked" ? (
              <button
                type="button"
                className="action-pill action-pill--md action-pill--accent"
                disabled={pendingBulkAction !== null || untrackedCount === 0}
                onClick={onManageAll}
              >
                {pendingBulkAction === "manage-all" ? <LoadingSpinner size="sm" label={copy.review.adoptingAllSkills} /> : null}
                {copy.review.adoptAllEligible}
              </button>
            ) : (
              <>
                <button
                  type="button"
                  className="action-pill action-pill--md"
                  onClick={() => toast(copy.inUse.importFolderComingSoon)}
                >
                  <FolderPlus size={14} />
                  {copy.inUse.importFolder}
                </button>
                <button
                  type="button"
                  className="action-pill action-pill--md action-pill--accent"
                  onClick={() => setCreateDialogOpen(true)}
                >
                  <Plus size={16} />
                  {copy.create.button}
                </button>
              </>
            )
          }
        />
        {hasData || projectColumns.columns.length > 0 ? (
          <>
            <FilterBar
              searchValue={filters.search}
              onSearchChange={(search) => updateFilters({ search })}
              searchPlaceholder={statusFilter === "untracked" ? copy.review.searchPlaceholder : copy.inUse.searchPlaceholder}
              searchLabel={statusFilter === "untracked" ? copy.review.searchLabel : copy.inUse.searchLabel}
              trailing={
                <>
                  {harnessParam ? (
                    <HarnessFilterChip
                      label={data?.harnessColumns.find((column) => column.harness === harnessParam)?.label ?? harnessParam}
                      onClear={clearHarnessFilter}
                    />
                  ) : null}
                  <SelectionMenu
                    value={statusFilter}
                    options={statusOptions}
                    active={statusFilter !== "all"}
                    ariaLabel={statusLabel(copy, statusFilter)}
                    onChange={setStatusFilter}
                  />
                </>
              }
            />
            {showSkillAgentTags ? (
              <SkillAgentFilterBar
                agents={knownAgents}
                selectedAgents={selectedAgents}
                onToggleAgent={toggleAgentFilter}
                onClearAgents={clearAgentFilters}
              />
            ) : null}
          </>
        ) : null}
        <SkillTagFilterBar
          tags={knownTags}
          selectedTags={selectedTags}
          onToggleTag={toggleTagFilter}
          onClearTags={clearTagFilters}
          extraFilters={allProjectOnly.length || projectScope ? <button type="button"
            className={`skill-tag-chip ${projectScope ? "skill-tag-chip--active" : ""}`}
            aria-pressed={projectScope} aria-label="Project skills" onClick={toggleProjectScope}>
            <span>Project skills</span><span className="skill-tag-chip__count">{allProjectOnly.length}</span>
          </button> : undefined}
          unlabeled={unlabeledCount || unlabeled ? { count: unlabeledCount, selected: unlabeled, onToggle: toggleUnlabeled } : undefined}
        />
      </div>

      {projectColumns.notices}
      {isInitialLoading ? (
        <div className="panel-state"><LoadingSpinner size="md" label={copy.inUse.loading} /></div>
      ) : controllerStatus === "error" ? (
        <div className="panel-state">{queryErrorMessage || copy.inUse.unableToLoad}</div>
      ) : isReady && data ? (
        sortedRows.length > 0 || projectOnly.length > 0 ? (
          <MatrixView
            projectColumns={projectColumns}
            projectOnly={projectOnly}
            projectSelection={projectBulk.selection}
            projectScope={projectScope}
            rows={sortedRows}
            harnessColumns={data.harnessColumns}
            checkedRefs={checkedRefs}
            selectedSkillRef={selectedRef}
            pendingToggleKeys={pendingToggleKeys}
            onOpenSkill={onOpenSkill}
            onToggleChecked={toggleChecked}
            onToggleCell={onToggleCell}
            onToggleStar={onToggleStar}
            onManageSkill={(ref) => void onManageSkill(ref)}
            onToggleAgent={toggleAgentFilter}
            showAgents={showSkillAgentTags}
            pendingStructuralActions={pendingStructuralActions}
            starredFilterActive={selectedTags.some((t) => tagIdentity(t) === "starred")}
            onToggleStarredFilter={() => toggleTagFilter("starred")}
          />
        ) : hasData || hasActiveFilters ? (
          <SkillsEmptyState copy={copy.filters} onResetFilters={clearFilters} />
        ) : (
          <div className="empty-panel">
            <h3 className="empty-panel__title">{copy.inUse.emptyTitle}</h3>
            <p className="empty-panel__body">{copy.inUse.emptyBody}</p>
            <div className="empty-panel__actions">
              <button type="button" className="action-pill action-pill--md" onClick={clearFilters} disabled={!hasActiveFilters}>
                {common.actions.clearFilters}
              </button>
            </div>
          </div>
        )
      ) : null}

      {projectColumns.overlay}

      <ProjectBulkActions bulk={projectBulk} enabled={projectColumns.registry?.userImportWritesAvailable === true}
        userCount={selectedCount} clearUsers={clearUserSelection} />
      {!projectBulk.chosen.length && selectedCount > 0 ? (
        <BulkActionBar
          selectedCount={selectedCount}
          pending={multiSelectPending ?? pendingUntrackedAction}
          onClear={clearUserSelection}
          showHarnessActions={selectedManagedCount > 0 && statusFilter !== "archived"}
          onEnableAll={onMultiSelectEnableAll}
          onDisableAll={onMultiSelectDisableAll}
          harnessOptions={bulkHarnessOptions}
          onEnableHarness={onMultiSelectEnableHarness}
          onDisableHarness={onMultiSelectDisableHarness}
          onDelete={handleDeleteSelected}
          showDestructiveAction={selectedDeletableCount > 0}
          onStarSelected={selectedManagedCount > 0 ? onMultiSelectStar : undefined}
          starLabel="Star"
          onTagSelected={selectedManagedCount > 0 ? onMultiSelectTag : undefined}
          knownTags={knownTagNames}
          onAgentSelected={selectedManagedCount > 0 ? onMultiSelectAgent : undefined}
          knownAgents={agentOptions}
          extraActions={
            selectedManagedCount > 0 || selectedAdoptableUntrackedCount > 0 ? (
              <>
                {selectedManagedCount > 0 ? (
                  <button type="button" className="bulk-bar__action" disabled={archivePending}
                    onClick={() => statusFilter === "archived" ? void changeSelectedArchive(false) : setArchiveDialogOpen(true)}>
                    {statusFilter === "archived" ? "Unarchive" : "Archive"}
                  </button>
                ) : null}
                {selectedAdoptableUntrackedCount > 0 ? (
              <button
                type="button"
                className="bulk-bar__action"
                onClick={() => void handleAdoptSelected()}
                disabled={pendingUntrackedAction !== null || multiSelectPending !== null}
              >
                {pendingUntrackedAction === "adopt" ? <LoadingSpinner size="sm" label={copy.review.adoptingSelected} /> : <Plus size={15} />}
                {selectedAdoptableUntrackedCount === selectedCount
                  ? copy.review.adoptSelected
                  : `${copy.review.adoptSelected} (${selectedAdoptableUntrackedCount})`}
              </button>
                ) : null}
              </>
            ) : null
          }
          destructive={{
            actionLabel: selectedManagedCount === 0 ? copy.review.deleteSelected : copy.bulk.delete,
            confirmTitle: selectedManagedCount === 0
              ? copy.review.deleteConfirmTitle(selectedDeletableCount)
              : copy.bulk.confirmTitle(selectedDeletableCount),
            confirmDescription: selectedManagedCount === 0
              ? copy.review.deleteConfirmDescription
              : copy.bulk.confirmDescription,
            confirmNote: selectedManagedCount === 0 ? copy.review.deleteConfirmNote : copy.bulk.confirmNote,
          }}
        />
      ) : null}

      
      <ConfirmActionDialog
        open={attachAgentsState !== null}
        onOpenChange={(open) => {
          if (!open) onCancelAttachAgents();
        }}
        title={attachAgentsState?.mode === "attach" ? "Attach agents?" : "Detach agents?"}
        description={
          attachAgentsState ? (
            <span>
              {formatAttachAgentPreview(
                attachAgentsState,
                data?.harnessColumns ?? [],
                selectedUntrackedRefs.size,
              )}
            </span>
          ) : ""
        }
        note={attachAgentsState?.mode === "detach" ? "Detaching leaves the skill installed on its harnesses." : undefined}
        confirmLabel={attachAgentsState?.mode === "attach" ? "Attach" : "Detach"}
        pendingLabel={attachAgentsState?.mode === "attach" ? "Attaching" : "Detaching"}
        confirmTone={attachAgentsState?.mode === "attach" ? "primary" : "danger"}
        onConfirm={onConfirmAttachAgents}
        isPending={multiSelectPending === "attach-agents"}
      />

      <ConfirmActionDialog
        open={archiveDialogOpen}
        title="Archive selected skills?"
        description="This removes the selected skills from all harnesses. Their files and tags remain in the library."
        confirmLabel="Archive"
        pendingLabel="Archiving..."
        isPending={archivePending}
        onOpenChange={setArchiveDialogOpen}
        onConfirm={() => changeSelectedArchive(true)}
      />
      <CreateSkillDialog open={createDialogOpen} onOpenChange={setCreateDialogOpen} />

      <SkillDetailModal
        open={isDesktopDetailOpen || Boolean(selectedSkillRef)}
        skillRef={selectedSkillRef}
        knownTags={knownTagNames}
        pendingToggleHarnesses={selectedPendingToggleHarnesses}
        pendingStructuralAction={selectedSkillRef ? pendingStructuralActions.get(selectedSkillRef) ?? null : null}
        onClose={closeSelectedSkill}
        onManageSkill={handleManageSkill}
        onToggleSkill={handleToggleSkill}
        onUpdateSkill={handleUpdateSkill}
        onRemoveSkill={handleRemoveSkill}
        onDeleteSkill={handleDeleteSkill}
      />
    </>
  );
}

const EMPTY_PENDING_TOGGLE_HARNESSES = new Set<string>();

function statusLabel(copy: ReturnType<typeof useSkillsCopy>, value: SkillsStatusFilter): string {
  if (value === "archived") return "Archived";
  if (value === "all") return copy.inUse.pills.all;
  if (value === "enabled") return copy.inUse.pills.enabled;
  if (value === "all-harnesses") return copy.inUse.pills.allHarnesses;
  if (value === "off") return copy.inUse.pills.off;
  return copy.review.title;
}

type AttachAgentsState = NonNullable<ReturnType<typeof useSkillsWorkspaceController>["context"]["attachAgentsState"]>;

function formatAttachAgentPreview(
  state: AttachAgentsState,
  harnessColumns: readonly { harness: string; label: string }[],
  skippedUnmanagedCount: number,
): string {
  const action = state.mode === "attach" ? "attach" : "detach";
  const changedCount = state.projection.changed.length;
  const bindingCount = state.projection.autoEnabled.length;
  const harnessLabels = formatHarnessNames(state.projection.autoEnabled.map((item) => item.harness), harnessColumns);
  const bindingText = state.mode === "attach"
    ? bindingCount > 0
      ? `creating ${bindingCount} new harness binding${bindingCount === 1 ? "" : "s"} on ${harnessLabels}`
      : "creating no new harness bindings"
    : "removing no harness bindings";
  const skippedRows = skippedUnmanagedCount > 0
    ? ` ${skippedUnmanagedCount} unmanaged selected row${skippedUnmanagedCount === 1 ? " is" : "s are"} skipped because only managed skills can be attached to agents.`
    : "";
  const skippedAgents = state.projection.skipped.length > 0
    ? ` ${state.projection.skipped.length} agent${state.projection.skipped.length === 1 ? " is" : "s are"} skipped: ${state.projection.skipped
        .map((item) => `${item.ref} (${item.reason})`)
        .join(", ")}.`
    : "";

  return `You are about to ${action} ${state.agentRefs.length} agent${state.agentRefs.length === 1 ? "" : "s"} across ${state.skillRefs.length} managed skill${state.skillRefs.length === 1 ? "" : "s"}. ${changedCount} agent${changedCount === 1 ? "" : "s"} will change, ${bindingText}.${skippedRows}${skippedAgents}`;
}

function formatHarnessNames(harnesses: string[], harnessColumns: readonly { harness: string; label: string }[]): string {
  const labelsByHarness = new Map(harnessColumns.map((column) => [column.harness, column.label]));
  const labels = Array.from(new Set(harnesses)).map((harness) => labelsByHarness.get(harness) ?? harness);
  if (labels.length === 0) return "no harnesses";
  if (labels.length === 1) return labels[0];
  return `${labels.slice(0, -1).join(", ")} and ${labels[labels.length - 1]}`;
}

function aggregateBulkHarnessState(values: readonly (boolean | null)[]): BulkHarnessState {
  if (values.length === 0) return "mixed";
  if (values.every((value) => value === true)) return "all";
  if (values.every((value) => value === false)) return "none";
  return "mixed";
}
