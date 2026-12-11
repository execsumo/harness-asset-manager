import { tagIdentity } from "../../../components/tags/tag-identity";
import { useSharedTagCounts } from "../../../components/tags/useSharedTagCounts";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Plus } from "lucide-react";

import {
  BulkActionBar,
  type BulkHarnessState,
  type MultiSelectAction,
} from "../../../components/BulkActionBar";
import { ArchiveBulkAction } from "../../../components/ArchiveBulkAction";
import { ConfirmActionDialog } from "../../../components/ConfirmActionDialog";
import { ErrorBanner } from "../../../components/ErrorBanner";
import { FilterBar } from "../../../components/FilterBar";
import { HarnessFilterChip } from "../../../components/HarnessFilterChip";
import { LoadingSpinner } from "../../../components/LoadingSpinner";
import { PageHeader } from "../../../components/PageHeader";
import { TagFilterBar } from "../../../components/tags/TagFilterBar";
import { useProjectColumns } from "../../projects/public";
import { McpServerDetailSheet } from "../components/detail/McpServerDetailSheet";
import { McpNeedsReviewDetailSheet } from "../components/detail/McpNeedsReviewDetailSheet";
import {
  McpConfigChoiceDialog,
  type McpConfigChoiceOption,
} from "../components/edit/McpConfigChoiceDialog";
import { McpInstallConfigDialog } from "../components/config/McpInstallConfigDialog";
import { McpFilterMenu } from "../components/McpFilterMenu";
import { McpServerMatrixView } from "../components/McpServerMatrixView";
import type {
  McpIdentityGroupDto,
  McpInventoryEntryDto,
} from "../api/management-types";
import { useCommonCopy } from "../../../i18n";
import { useMcpCopy } from "../i18n";
import type { McpInstallConfigValues } from "../model/install-config";
import {
  extractMcpTagCounts,
  filterMcpServersInUse,
  matrixCellFor,
  pillCounts,
  type InUsePillValue,
  isMcpHarnessAddressable,
} from "../model/selectors";
import { useMcpEnableWorkflow } from "../model/use-mcp-enable-workflow";
import { useMcpManagementController } from "../model/use-mcp-management-controller";
import { useSetMcpServerArchivedMutation, useSetMcpServerTagsMutation } from "../api/management-queries";

const DETAIL_PARAM = "server";
const STATUS_VALUES: InUsePillValue[] = [
  "all",
  "enabled",
  "all-harnesses",
  "unbound",
  "drifted",
  "untracked",
  "archived",
];

function isMcpStatusFilter(value: string | null): value is InUsePillValue {
  return value !== null && STATUS_VALUES.includes(value as InUsePillValue);
}

export default function McpInUsePage() {
  const {
    status,
    inventory: userInventory,
    needsReviewByServer,
    isInitialLoading,
    isNeedsReviewByServerLoading,
    pendingServerKeys,
    pendingAdoptKeys,
    pendingPerHarnessKeys,
    queryErrorMessage,
    actionErrorMessage,
    dismissActionError,
    handleSetServerHarnesses,
    handleUninstallServer,
    handleEnableInHarness,
    handleDisableInHarness,
    handleResolveConfig,
    handleAdoptConfig,
    multiSelectedNames,
    multiSelectPending,
    handlePruneMultiSelect,
    handleToggleMultiSelect,
    handleClearMultiSelect,
    handleMultiSelectEnableAll,
    handleMultiSelectDisableAll,
    handleMultiSelectUninstall,
    handleMultiSelectTag,
    handleMultiSelectStar,
  } = useMcpManagementController();

  const inventory = status === "ready" ? userInventory : null;
  const archiveMutation = useSetMcpServerArchivedMutation();
  const [searchParams, setSearchParams] = useSearchParams();
  const selectedName = searchParams.get(DETAIL_PARAM);
  const [confirmUninstallName, setConfirmUninstallName] = useState<string | null>(null);
  const [pageActionErrorMessage, setPageActionErrorMessage] = useState("");
  const [search, setSearch] = useState("");
  const [selectedUntrackedNames, setSelectedUntrackedNames] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const [adoptingSelected, setAdoptingSelected] = useState(false);
  const [bulkHarnessPending, setBulkHarnessPending] = useState<MultiSelectAction | null>(null);
  const [chooseConfigName, setChooseConfigName] = useState<string | null>(null);
  const setTagsMutation = useSetMcpServerTagsMutation();

  const copy = useMcpCopy();
  const common = useCommonCopy();

  const statusParam = searchParams.get("status");
  const statusFilter: InUsePillValue = isMcpStatusFilter(statusParam) ? statusParam : "all";
  const setStatusFilter = useCallback(
    (next: InUsePillValue) => {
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
    () => extractMcpTagCounts(inventory),
    [inventory],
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
      const serverEntry = inventory?.entries.find((e) => e.name === name);
      if (!serverEntry) return;
      const currentTags = serverEntry.tags || [];
      const isStarred = currentTags.some((t) => tagIdentity(t) === "starred");
      const nextTags = isStarred
        ? currentTags.filter((t) => tagIdentity(t) !== "starred")
        : ["starred", ...currentTags.filter((t) => tagIdentity(t) !== "starred")];
      await setTagsMutation.mutateAsync({ name, tags: nextTags });
    },
    [inventory, setTagsMutation],
  );

  const {
    requestEnable,
    requestBulkEnable,
    pendingConfig: pendingEnableConfig,
    cancelConfig: cancelEnableConfig,
    submitConfig: submitEnableConfig,
    configError: enableConfigError,
  } = useMcpEnableWorkflow({
    loadErrorMessage: copy.detail.unableToLoadInstallConfig,
    bulkRequiresSingleMessage: copy.detail.installConfig.bulkRequiresSingle,
  });

  const groupMap = useMemo(
    () => new Map((needsReviewByServer?.servers ?? []).map((g) => [g.name, g])),
    [needsReviewByServer],
  );

  const entries = useMemo(
    () => filterMcpServersInUse(inventory, { search, pill: statusFilter, harness: harnessParam, tags: selectedTags }),
    [inventory, search, statusFilter, harnessParam, selectedTags],
  );
  const counts = useMemo(() => pillCounts(inventory), [inventory]);
  const hasData = (inventory?.entries.length ?? 0) > 0;
  const isReviewView = statusFilter === "untracked";
  const projectColumns = useProjectColumns("mcp");
  // An archived User entry must not hide a matching project server from All.
  const activeUserNames = useMemo(
    () => new Set((inventory?.entries ?? []).filter((entry) => !entry.archived).map((entry) => entry.name)),
    [inventory],
  );
  const userFiltersActive = statusFilter !== "all" || harnessParam != null || selectedTags.length > 0;
  const projectOnly = projectColumns.projectOnly(activeUserNames, search, userFiltersActive);
  const filtersActive = search !== "" || userFiltersActive;

  const inventoryIssueMessage = inventory?.issues?.length
    ? copy.inUse.inventoryIssue(inventory.issues.length)
    : "";
  const visibleActionErrorMessage =
    actionErrorMessage || enableConfigError || pageActionErrorMessage;

  const visibleManagedNames = useMemo(
    () => new Set(entries.filter((entry) => entry.kind === "managed").map((entry) => entry.name)),
    [entries],
  );

  // Keep only currently visible rows selected as filters or inventory change.
  useEffect(() => {
    handlePruneMultiSelect(visibleManagedNames);
  }, [handlePruneMultiSelect, visibleManagedNames]);

  useEffect(() => {
    setSelectedUntrackedNames((current) => {
      const visibleUntracked = new Set(
        entries
          .filter((entry) => entry.kind === "unmanaged")
          .map((entry) => entry.name),
      );
      let changed = false;
      const next = new Set<string>();
      for (const name of current) {
        if (visibleUntracked.has(name)) next.add(name);
        else changed = true;
      }
      return changed ? next : current;
    });
  }, [entries, groupMap]);

  const toggleUntrackedSelected = useCallback((name: string) => {
    setSelectedUntrackedNames((current) => {
      const next = new Set(current);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  }, []);

  const handleAdoptSelected = useCallback(async () => {
    const names = entries
      .filter((entry) => {
        if (entry.kind !== "unmanaged" || !selectedUntrackedNames.has(entry.name)) return false;
        const group = groupMap.get(entry.name);
        return group ? group.identical : true;
      })
      .map((entry) => entry.name);
    if (names.length === 0) return;
    setAdoptingSelected(true);
    try {
      for (const name of names) {
        try {
          await handleAdoptConfig(name);
        } catch {
          // Handled by controller actionErrorMessage
        }
      }
      setSelectedUntrackedNames(new Set());
    } finally {
      setAdoptingSelected(false);
    }
  }, [entries, groupMap, handleAdoptConfig, selectedUntrackedNames]);

  const identicalServers = useMemo(() => {
    return entries.filter((e) => {
      if (e.kind !== "unmanaged") return false;
      const g = groupMap.get(e.name);
      return g ? g.identical : true;
    });
  }, [entries, groupMap]);
  const identicalCount = identicalServers.length;

  const onAdoptIdenticalServers = useCallback(async () => {
    for (const server of identicalServers) {
      try {
        await handleAdoptConfig(server.name);
      } catch {
        // Handled by controller
      }
    }
  }, [handleAdoptConfig, identicalServers]);

  const findEntry = useCallback(
    (name: string): McpInventoryEntryDto | null =>
      inventory?.entries.find((entry) => entry.name === name) ?? null,
    [inventory],
  );

  const findHarnessLabel = useCallback(
    (harness: string): string =>
      inventory?.columns.find((column) => column.harness === harness)?.label ?? harness,
    [inventory],
  );

  const requestConfiguredEnable = useCallback(
    (
      name: string,
      targetLabel: string,
      onProceed: (config?: McpInstallConfigValues) => void,
    ): void => {
      const entry = findEntry(name);
      if (!entry) return;
      requestEnable(entry, targetLabel, onProceed);
    },
    [findEntry, requestEnable],
  );

  const handleCardSetHarnesses = useCallback(
    (
      name: string,
      target: "enabled" | "disabled",
      config?: McpInstallConfigValues,
    ): void => {
      if (target === "disabled") {
        void handleSetServerHarnesses(name, target, config);
        return;
      }
      requestConfiguredEnable(name, copy.detail.installConfig.allHarnesses, (nextConfig) => {
        void handleSetServerHarnesses(name, target, nextConfig);
      });
    },
    [copy.detail.installConfig.allHarnesses, handleSetServerHarnesses, requestConfiguredEnable],
  );

  const handleMatrixEnableHarness = useCallback(
    (name: string, harness: string): void => {
      requestConfiguredEnable(name, findHarnessLabel(harness), (config) => {
        void handleEnableInHarness(name, harness, config);
      });
    },
    [findHarnessLabel, handleEnableInHarness, requestConfiguredEnable],
  );

  const handleBulkEnableAll = useCallback(async (): Promise<void> => {
    const selectedNames = Array.from(multiSelectedNames);
    const selectedEntries = selectedNames
      .map((name) => findEntry(name))
      .filter((entry): entry is McpInventoryEntryDto => Boolean(entry));
    await requestBulkEnable(
      selectedEntries,
      (entry) => handleCardSetHarnesses(entry.name, "enabled"),
      async () => {
        setPageActionErrorMessage("");
        await handleMultiSelectEnableAll();
      },
      setPageActionErrorMessage,
    );
  }, [
    findEntry,
    handleCardSetHarnesses,
    handleMultiSelectEnableAll,
    multiSelectedNames,
    requestBulkEnable,
  ]);

  const dismissVisibleActionError = useCallback(() => {
    dismissActionError();
    setPageActionErrorMessage("");
  }, [dismissActionError]);

  const setDetailName = useCallback(
    (name: string | null) => {
      const next = new URLSearchParams(searchParams);
      if (name) {
        next.set(DETAIL_PARAM, name);
      } else {
        next.delete(DETAIL_PARAM);
      }
      setSearchParams(next, { replace: !name });
    },
    [searchParams, setSearchParams],
  );

  const pendingForSelected = useMemo(() => {
    if (!selectedName) return new Set<string>();
    const result = new Set<string>();
    for (const key of pendingPerHarnessKeys) {
      const [name, harness] = key.split(":", 2);
      if (name === selectedName) result.add(harness);
    }
    return result;
  }, [pendingPerHarnessKeys, selectedName]);

  const isUninstallingSelected =
    selectedName !== null && pendingServerKeys.has(selectedName);
  const isServerPendingSelected =
    selectedName !== null && pendingServerKeys.has(selectedName);

  const isAdoptPending = useCallback(
    (name: string) =>
      pendingAdoptKeys.has(name) ||
      Array.from(pendingAdoptKeys).some((key) => key.startsWith(`${name}:`)),
    [pendingAdoptKeys],
  );

  const confirmUninstall = useCallback(
    (name: string) => setConfirmUninstallName(name),
    [],
  );

  const executeUninstall = useCallback(async () => {
    const target = confirmUninstallName;
    if (!target) return;
    setConfirmUninstallName(null);
    await handleUninstallServer(target);
    if (selectedName === target) {
      setDetailName(null);
    }
  }, [confirmUninstallName, handleUninstallServer, selectedName, setDetailName]);

  const clearFilters = useCallback(() => {
    setSearch("");
    const params = new URLSearchParams(searchParams);
    params.delete("status");
    params.delete("harness");
    params.delete("tag");
    setSearchParams(params, { replace: true });
  }, [searchParams, setSearchParams]);

  const selectedEntry = useMemo(
    () => (selectedName ? findEntry(selectedName) : null),
    [findEntry, selectedName],
  );
  const selectedGroup = useMemo(
    () => (selectedName ? groupMap.get(selectedName) ?? null : null),
    [groupMap, selectedName],
  );
  const isSelectedUntracked = Boolean(
    selectedEntry ? selectedEntry.kind === "unmanaged" : selectedGroup,
  );

  const chooseConfigGroup = useMemo(
    () => (chooseConfigName ? groupMap.get(chooseConfigName) ?? null : null),
    [chooseConfigName, groupMap],
  );

  const selectedUntrackedCount = selectedUntrackedNames.size;
  const selectedManagedEntries = useMemo(
    () => Array.from(multiSelectedNames)
      .map((name) => findEntry(name))
      .filter((entry): entry is McpInventoryEntryDto => Boolean(entry && entry.kind === "managed")),
    [findEntry, multiSelectedNames],
  );
  const selectedManagedCount = selectedManagedEntries.length;
  const selectedAdoptableUntrackedCount = entries.filter((entry) => {
    if (entry.kind !== "unmanaged" || !selectedUntrackedNames.has(entry.name)) return false;
    const group = groupMap.get(entry.name);
    return group ? group.identical : true;
  }).length;
  const bulkHarnessOptions = inventory?.columns
    .filter(isMcpHarnessAddressable)
    .map((column) => ({
      harness: column.harness,
      label: column.label,
      state: aggregateBulkHarnessState(
        selectedManagedEntries.map((entry) => {
          const action = matrixCellFor(entry, column, copy).action;
          if (action === "disable") return true;
          if (action === "enable") return false;
          return null;
        }),
      ),
    }));

  const handleBulkEnableHarness = useCallback(
    async (harness: string): Promise<void> => {
      const column = inventory?.columns.find((candidate) => candidate.harness === harness);
      const selectedEntries = Array.from(multiSelectedNames)
        .map((name) => findEntry(name))
        .filter((entry): entry is McpInventoryEntryDto =>
          Boolean(entry && column && entry.kind === "managed" && matrixCellFor(entry, column, copy).action === "enable"),
        );
      if (selectedEntries.length === 0) return;
      setBulkHarnessPending("enable-all");
      try {
        if (selectedEntries.length === 1 && selectedEntries[0].installConfigStatus.missingRequired.length === 0) {
          await handleEnableInHarness(selectedEntries[0].name, harness, undefined, true);
          handleClearMultiSelect();
          return;
        }
        await requestBulkEnable(
          selectedEntries,
          (entry) => {
            requestConfiguredEnable(entry.name, findHarnessLabel(harness), (config) => {
              void handleEnableInHarness(entry.name, harness, config, true)
                .then(handleClearMultiSelect)
                .catch(() => undefined);
            });
          },
          async () => {
            await Promise.all(
              selectedEntries.map((entry) => handleEnableInHarness(entry.name, harness, undefined, true)),
            );
            handleClearMultiSelect();
          },
          setPageActionErrorMessage,
        );
      } catch {
        // The controller has already surfaced the mutation failure.
      } finally {
        setBulkHarnessPending(null);
      }
    },
    [
      copy,
      findEntry,
      findHarnessLabel,
      handleClearMultiSelect,
      handleEnableInHarness,
      inventory?.columns,
      multiSelectedNames,
      requestBulkEnable,
      requestConfiguredEnable,
    ],
  );

  const handleBulkDisableHarness = useCallback(
    async (harness: string): Promise<void> => {
      const column = inventory?.columns.find((candidate) => candidate.harness === harness);
      const names = Array.from(multiSelectedNames).filter((name) => {
        const entry = findEntry(name);
        return Boolean(entry && column && entry.kind === "managed" && matrixCellFor(entry, column, copy).action === "disable");
      });
      if (names.length === 0) return;
      setBulkHarnessPending("disable-all");
      try {
        await Promise.all(names.map((name) => handleDisableInHarness(name, harness, true)));
        handleClearMultiSelect();
      } catch {
        // The controller has already surfaced the mutation failure.
      } finally {
        setBulkHarnessPending(null);
      }
    },
    [copy, findEntry, handleClearMultiSelect, handleDisableInHarness, inventory?.columns, multiSelectedNames],
  );

  return (
    <>
      <div className="page-chrome">
        <PageHeader
          title={copy.inUse.title}
          subtitle={isReviewView ? copy.review.subtitle(counts.untracked) : copy.inUse.subtitle}
          actions={
            <>
              {isReviewView && identicalCount > 0 ? (
                <button
                  type="button"
                  className="action-pill action-pill--md action-pill--accent"
                  onClick={() => {
                    void onAdoptIdenticalServers();
                  }}
                >
                  {copy.review.adoptIdentical(identicalCount)}
                </button>
              ) : null}
              <Link
                to="/marketplace/mcp"
                className={`action-pill action-pill--md ${!isReviewView || identicalCount === 0 ? "action-pill--accent" : ""}`}
              >
                {common.actions.browseMarketplace}
              </Link>
            </>
          }
        />
        {hasData || projectColumns.columns.length > 0 ? (
          <>
            <FilterBar
              searchValue={search}
              onSearchChange={setSearch}
              searchPlaceholder={copy.inUse.searchPlaceholder}
              searchLabel={copy.inUse.searchLabel}
              trailing={
                <>
                  {harnessParam ? (
                    <HarnessFilterChip label={findHarnessLabel(harnessParam)} onClear={clearHarnessFilter} />
                  ) : null}
                  <McpFilterMenu pill={statusFilter} counts={counts} onChange={setStatusFilter} />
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

      {visibleActionErrorMessage ? (
        <ErrorBanner message={visibleActionErrorMessage} onDismiss={dismissVisibleActionError} />
      ) : null}
      {inventoryIssueMessage ? <ErrorBanner message={inventoryIssueMessage} /> : null}

      {projectColumns.notices}
      {status === "error" ? <ErrorBanner message={queryErrorMessage || copy.inUse.unableToLoad} /> : null}
      {isInitialLoading ? (
        <div className="panel-state">
          <LoadingSpinner size="md" label={copy.inUse.loading} />
        </div>
      ) : entries.length > 0 || projectOnly.length > 0 ? (
        <McpServerMatrixView
          projectColumns={projectColumns}
          projectOnly={projectOnly}
          entries={entries}
          columns={inventory?.columns ?? []}
          pendingServerKeys={pendingServerKeys}
          pendingAdoptKeys={pendingAdoptKeys}
          pendingPerHarnessKeys={pendingPerHarnessKeys}
          checkedNames={multiSelectedNames}
          checkedUntrackedNames={selectedUntrackedNames}
          groupsByName={groupMap}
          onOpenDetail={setDetailName}
          onToggleChecked={handleToggleMultiSelect}
          onToggleCheckedUntracked={toggleUntrackedSelected}
          onEnableHarness={handleMatrixEnableHarness}
          onDisableHarness={(name, harness) => {
            void handleDisableInHarness(name, harness);
          }}
          onAdopt={(name) => void handleAdoptConfig(name)}
          onChooseConfigToAdopt={setChooseConfigName}
          onToggleStar={handleToggleStar}
          starredFilterActive={starredFilterActive}
          onToggleStarredFilter={onToggleStarredFilter}
        />
      ) : inventory ? (
        hasData || (filtersActive && projectColumns.columns.length > 0) ? (
          <div className="empty-panel">
            <h3 className="empty-panel__title">
              {isReviewView ? "No MCP configs need review" : common.status.noMatches}
            </h3>
            <p className="empty-panel__body">
              {isReviewView
                ? (search
                    ? copy.review.noMatchesBody
                    : "Your harness configs only reference MCP servers that harness-asset-manager already tracks.")
                : copy.inUse.noMatchesBody}
            </p>
            <div className="empty-panel__actions">
              <button
                type="button"
                className="action-pill action-pill--md"
                onClick={clearFilters}
                disabled={!filtersActive}
              >
                {common.actions.clearFilters}
              </button>
            </div>
          </div>
        ) : (
          <div className="empty-panel">
            <h3 className="empty-panel__title">
              {isReviewView ? "No MCP configs need review" : copy.inUse.emptyTitle}
            </h3>
            <p className="empty-panel__body">
              {isReviewView
                ? "Your harness configs only reference MCP servers that harness-asset-manager already tracks."
                : copy.inUse.emptyBody}
            </p>
            <div className="empty-panel__actions">
              <Link
                to="/marketplace/mcp"
                className="action-pill action-pill--md action-pill--accent"
              >
                {common.actions.openMarketplace}
              </Link>
            </div>
          </div>
        )
      ) : null}

      {selectedName && isSelectedUntracked ? (
        <McpNeedsReviewDetailSheet
          name={selectedName}
          group={selectedGroup}
          isLoading={isNeedsReviewByServerLoading && !selectedGroup}
          errorMessage=""
          pending={isAdoptPending(selectedName)}
          onClose={() => setDetailName(null)}
          onAdopt={() => {
            if (selectedName) {
              void handleAdoptConfig(selectedName).then(() => setDetailName(null));
            }
          }}
          onChooseConfigToAdopt={() => {
            if (selectedName) {
              setDetailName(null);
              setChooseConfigName(selectedName);
            }
          }}
        />
      ) : selectedName && inventory ? (
        <McpServerDetailSheet
          name={selectedName}
          knownTags={knownTagNames}
          columns={inventory.columns}
          pendingPerHarness={pendingForSelected}
          isServerPending={isServerPendingSelected}
          isUninstalling={isUninstallingSelected}
          onClose={() => setDetailName(null)}
          onEnableHarness={(harness, config) => {
            if (selectedName) void handleEnableInHarness(selectedName, harness, config);
          }}
          onDisableHarness={(harness) => {
            if (selectedName) void handleDisableInHarness(selectedName, harness);
          }}
          onResolveConfig={(args) => {
            if (!selectedName) return Promise.resolve();
            return handleResolveConfig(selectedName, args);
          }}
          onUninstall={() => {
            if (selectedName) confirmUninstall(selectedName);
          }}
        />
      ) : null}

      {chooseConfigGroup ? (
        <McpConfigChoiceDialog
          open
          mode="adopt"
          serverName={chooseConfigGroup.name}
          options={optionsForGroup(chooseConfigGroup)}
          pending={isAdoptPending(chooseConfigGroup.name)}
          onClose={() => setChooseConfigName(null)}
          onConfirm={async (option) => {
            await handleAdoptConfig(chooseConfigGroup.name, {
              observedHarness: option.observedHarness,
              harnesses: chooseConfigGroup.sightings.map((sighting) => sighting.harness),
            });
            setChooseConfigName(null);
          }}
        />
      ) : null}

      <BulkActionBar
        selectedCount={selectedManagedCount + selectedUntrackedCount}
        pending={multiSelectPending ?? bulkHarnessPending}
        onClear={() => {
          handleClearMultiSelect();
          setSelectedUntrackedNames(new Set());
        }}
        showHarnessActions={selectedManagedCount > 0 && statusFilter !== "archived"}
        onEnableAll={handleBulkEnableAll}
        onDisableAll={handleMultiSelectDisableAll}
        harnessOptions={bulkHarnessOptions}
        onEnableHarness={handleBulkEnableHarness}
        onDisableHarness={handleBulkDisableHarness}
        onDelete={handleMultiSelectUninstall}
        showDestructiveAction={selectedManagedCount > 0}
        onTagSelected={selectedManagedCount > 0 ? handleMultiSelectTag : undefined}
        onStarSelected={selectedManagedCount > 0 ? handleMultiSelectStar : undefined}
        starLabel="Star"
        knownTags={knownTagNames}
        extraActions={
          <>
          <ArchiveBulkAction count={selectedManagedCount} archived={statusFilter === "archived"} pending={archiveMutation.isPending} onChange={async (archived) => { const results = await Promise.allSettled(selectedManagedEntries.map((entry) => archiveMutation.mutateAsync({ name: entry.name, archived }))); const failed = results.filter((result) => result.status === "rejected").length; if (failed) setPageActionErrorMessage(`${failed} servers could not be updated.`); handleClearMultiSelect(); }} />
          {selectedAdoptableUntrackedCount > 0 ? (
            <button
              type="button"
              className="bulk-bar__action"
              onClick={() => void handleAdoptSelected()}
              disabled={adoptingSelected || multiSelectPending !== null}
            >
              {adoptingSelected ? (
                <LoadingSpinner size="sm" label={copy.inUse.adoptingSelected || "Adopting selected servers..."} />
              ) : (
                <Plus size={15} />
              )}
              {selectedAdoptableUntrackedCount === selectedUntrackedCount
                ? (copy.inUse.adoptSelected || "Adopt selected")
                : `${copy.inUse.adoptSelected || "Adopt selected"} (${selectedAdoptableUntrackedCount})`}
            </button>
          ) : null}
          </>
        }
        destructive={{
          actionLabel: copy.inUse.uninstall.action,
          confirmTitle: copy.inUse.uninstall.bulkTitle(selectedManagedCount),
          confirmDescription: copy.inUse.uninstall.description,
        }}
      />

      {projectColumns.overlay}
      <ConfirmActionDialog
        open={confirmUninstallName !== null}
        title={copy.inUse.uninstall.title(uninstallDisplayName(inventory, confirmUninstallName, copy.inUse.uninstall.fallbackName))}
        description={copy.inUse.uninstall.singleDescription}
        confirmLabel={copy.inUse.uninstall.action}
        pendingLabel={copy.inUse.uninstall.pending}
        isPending={false}
        onOpenChange={(open) => {
          if (!open) setConfirmUninstallName(null);
        }}
        onConfirm={executeUninstall}
      />
      <McpInstallConfigDialog
        pending={pendingEnableConfig}
        installing={false}
        onClose={cancelEnableConfig}
        onSubmit={submitEnableConfig}
      />
    </>
  );
}

function optionsForGroup(group: McpIdentityGroupDto): McpConfigChoiceOption[] {
  return group.sightings.map((sighting) => ({
    id: `harness:${sighting.harness}`,
    sourceKind: "harness",
    observedHarness: sighting.harness,
    label: sighting.label,
    logoKey: sighting.logoKey,
    configPath: sighting.configPath,
    payloadPreview: sighting.payloadPreview,
    spec: sighting.spec,
    env: sighting.env ?? [],
    recommended: sighting.recommended,
  }));
}

function uninstallDisplayName(
  inventory: { entries: { name: string; displayName: string }[] } | null,
  name: string | null,
  fallbackName = "this server",
): string {
  if (!inventory || !name) return fallbackName;
  const entry = inventory.entries.find((e) => e.name === name);
  return entry?.displayName ?? name;
}

function aggregateBulkHarnessState(values: readonly (boolean | null)[]): BulkHarnessState {
  if (values.length === 0) return "mixed";
  if (values.every((value) => value === true)) return "all";
  if (values.every((value) => value === false)) return "none";
  return "mixed";
}
