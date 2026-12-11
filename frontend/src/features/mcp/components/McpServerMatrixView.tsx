import { tagIdentity } from "../../../components/tags/tag-identity";
import { useMemo, useState } from "react";
import { AlertTriangle, Loader2, Star } from "lucide-react";

import { CardSelectCheckbox, SelectAllCheckbox } from "../../../components/cards/CardSelectCheckbox";
import {
  MatrixHarnessCellTarget,
  MatrixHarnessIcon,
  MatrixSortableHeader,
  MatrixTable,
} from "../../../components/matrix";
import { UiTooltip } from "../../../components/ui/UiTooltip";
import {
  arrangeMatrixRows, isProjectSortKey, projectMatrixMinWidth, ProjectColumnCells, ProjectColumnHeaders, ProjectOnlyMatrixRow,
  type ProjectColumnsModel, type ProjectOnlyEntry, type ProjectSortKey,
} from "../../projects/public";
import type {
  McpIdentityGroupDto,
  McpInventoryColumnDto,
  McpInventoryEntryDto,
} from "../api/management-types";
import { useMcpCopy, type McpCopy } from "../i18n";
import {
  matrixCellFor,
  matrixColumns,
  matrixCoverage,
  mcpSortKeysEqual,
  sortMcpRows,
  type McpMatrixCellModel,
  type McpSortKey,
  type McpSortState,
} from "../model/selectors";
import { McpHarnessLogoStack } from "./McpHarnessLogoStack";

interface McpServerMatrixViewProps {
  projectColumns?: ProjectColumnsModel;
  projectOnly?: readonly ProjectOnlyEntry[];
  entries: McpInventoryEntryDto[];
  columns: McpInventoryColumnDto[];
  pendingServerKeys: ReadonlySet<string>;
  pendingAdoptKeys?: ReadonlySet<string>;
  pendingPerHarnessKeys: ReadonlySet<string>;
  checkedNames: ReadonlySet<string>;
  checkedUntrackedNames?: ReadonlySet<string>;
  groupsByName?: ReadonlyMap<string, McpIdentityGroupDto>;
  onOpenDetail: (name: string) => void;
  onToggleChecked: (name: string) => void;
  onToggleCheckedUntracked?: (name: string) => void;
  onEnableHarness: (name: string, harness: string) => void;
  onDisableHarness: (name: string, harness: string) => void;
  onAdopt?: (name: string) => void;
  onChooseConfigToAdopt?: (name: string) => void;
  onToggleStar?: (name: string) => void;
  starredFilterActive?: boolean;
  onToggleStarredFilter?: () => void;
}

type MatrixSortKey = McpSortKey | ProjectSortKey;
type MatrixSortState = { key: MatrixSortKey; direction: McpSortState["direction"] };

function matrixKeysEqual(a: MatrixSortKey, b: MatrixSortKey): boolean {
  if (isProjectSortKey(a)) return isProjectSortKey(b) && a.project === b.project;
  return !isProjectSortKey(b) && mcpSortKeysEqual(a, b);
}

const INITIAL_SORT: MatrixSortState = { key: "name", direction: "asc" };

export function McpServerMatrixView({
  projectColumns,
  projectOnly = [],
  entries,
  columns,
  pendingServerKeys,
  pendingAdoptKeys,
  pendingPerHarnessKeys,
  checkedNames,
  checkedUntrackedNames,
  groupsByName,
  onOpenDetail,
  onToggleChecked,
  onToggleCheckedUntracked,
  onEnableHarness,
  onDisableHarness,
  onAdopt,
  onChooseConfigToAdopt,
  onToggleStar,
  starredFilterActive = false,
  onToggleStarredFilter,
}: McpServerMatrixViewProps) {
  const copy = useMcpCopy();
  const displayColumns = matrixColumns({ columns });
  const [sort, setSort] = useState<MatrixSortState>(INITIAL_SORT);
  const sortedEntries = useMemo(
    () => isProjectSortKey(sort.key) ? entries : sortMcpRows(entries, columns, { key: sort.key, direction: sort.direction }, copy),
    [entries, columns, sort, copy],
  );
  const arranged = projectColumns
    ? arrangeMatrixRows(sortedEntries, (entry) => entry.displayName || entry.name, (entry) => entry.name, projectOnly, sort, projectColumns)
    : sortedEntries.map((entry) => ({ kind: "user" as const, entry }));

  const isAdoptPending = (name: string) =>
    Boolean(
      pendingAdoptKeys &&
        (pendingAdoptKeys.has(name) ||
          Array.from(pendingAdoptKeys).some((key) => key.startsWith(`${name}:`))),
    );

  // Every visible row participates in selection. Bulk actions partition the
  // selection by capability instead of silently excluding review rows.
  const selectableEntries = sortedEntries.filter(
    (entry) => !pendingServerKeys.has(entry.name) && !isAdoptPending(entry.name),
  );
  const selectedSelectableCount = selectableEntries.filter((entry) =>
    entry.kind === "unmanaged"
      ? Boolean(checkedUntrackedNames?.has(entry.name))
      : checkedNames.has(entry.name),
  ).length;

  const toggleAll = () => {
    const shouldSelect = selectedSelectableCount !== selectableEntries.length;
    for (const entry of selectableEntries) {
      const isSelected = entry.kind === "unmanaged"
        ? Boolean(checkedUntrackedNames?.has(entry.name))
        : checkedNames.has(entry.name);
      if (isSelected !== shouldSelect) {
        if (entry.kind === "unmanaged" && onToggleCheckedUntracked) {
          onToggleCheckedUntracked(entry.name);
        } else {
          onToggleChecked(entry.name);
        }
      }
    }
  };

  const requestSort = (key: MatrixSortKey) => {
    setSort((current) => {
      if (matrixKeysEqual(current.key, key)) {
        return { key, direction: current.direction === "asc" ? "desc" : "asc" };
      }
      return { key, direction: "asc" };
    });
  };

  return (
    <MatrixTable
      ariaLabel={copy.detail.matrix.ariaLabel}
      minWidth={projectMatrixMinWidth(projectColumns, displayColumns.length, 272)}
      harnessColumnWidth="52px"
      compactColumnWidth="140px"
      coverageColumnWidth="132px"
    >
      <thead className="matrix-table__head">
        <tr>
          <th className="matrix-table__th matrix-table__th--checkbox">
            <SelectAllCheckbox
              selectedCount={selectedSelectableCount}
              totalCount={selectableEntries.length}
              onToggle={toggleAll}
              label="visible MCP servers"
            />
          </th>
          <MatrixSortableHeader
            label={copy.detail.matrix.serverColumn}
            align="identity"
            active={matrixKeysEqual(sort.key, "name")}
            direction={sort.direction}
            onClick={() => requestSort("name")}
          />
          <th className="matrix-table__th matrix-table__th--star">
            <UiTooltip content="Starred">
              <button
                type="button"
                className="matrix-table__sort-btn matrix-table__sort-btn--harness matrix-table__star-header-btn"
                data-active={starredFilterActive ? "true" : undefined}
                aria-pressed={starredFilterActive}
                aria-label="Filter by starred"
                onClick={onToggleStarredFilter}
              >
                <Star size={16} fill="currentColor" aria-hidden="true" />
              </button>
            </UiTooltip>
          </th>
          {displayColumns.map((column) => {
            const key: McpSortKey = { harness: column.harness };
            return (
              <MatrixSortableHeader
                key={column.harness}
                label={column.label}
                align="harness"
                active={matrixKeysEqual(sort.key, key)}
                direction={sort.direction}
                logoOnly
                leading={
                  <MatrixHarnessIcon
                    label={column.label}
                    logoKey={column.logoKey}
                    harness={column.harness}
                  />
                }
                srLabel={`Sort by ${column.label}`}
                onClick={() => requestSort(key)}
              />
            );
          })}
          {projectColumns ? (
            <ProjectColumnHeaders model={projectColumns} sortKey={sort.key} direction={sort.direction} onSort={requestSort} />
          ) : null}
          <th className="matrix-table__th matrix-table__th--compact" aria-label={copy.detail.matrix.harnessesColumn}>
            {copy.detail.matrix.harnessesColumn}
          </th>
          <MatrixSortableHeader
            label={copy.detail.matrix.enabledColumn}
            align="end"
            active={matrixKeysEqual(sort.key, "coverage")}
            direction={sort.direction}
            onClick={() => requestSort("coverage")}
          />
        </tr>
      </thead>
      <tbody>
        {arranged.map((row) => {
          if (row.kind === "project") return projectColumns ? (
            <ProjectOnlyMatrixRow key={`project:${row.entry.slug}`} model={projectColumns} entry={row.entry} harnessCount={displayColumns.length} />
          ) : null;
          const { entry } = row;
          const isUntracked = entry.kind === "unmanaged";
          const group = groupsByName?.get(entry.name);
          const isChecked = isUntracked
            ? Boolean(checkedUntrackedNames?.has(entry.name))
            : checkedNames.has(entry.name);
          return (
            <McpMatrixRow
              key={`user:${entry.name}`}
              entry={entry}
              projectColumns={projectColumns}
              columns={displayColumns}
              pendingServer={pendingServerKeys.has(entry.name)}
              pendingAdopt={isAdoptPending(entry.name)}
              pendingPerHarnessKeys={pendingPerHarnessKeys}
              checked={isChecked}
              group={group}
              onOpenDetail={onOpenDetail}
              onToggleChecked={isUntracked && onToggleCheckedUntracked ? onToggleCheckedUntracked : onToggleChecked}
              onEnableHarness={onEnableHarness}
              onDisableHarness={onDisableHarness}
              onAdopt={onAdopt}
              onChooseConfigToAdopt={onChooseConfigToAdopt}
              onToggleStar={onToggleStar}
              copy={copy}
            />
          );
        })}
      </tbody>
    </MatrixTable>
  );
}

function McpMatrixRow({
  entry,
  projectColumns,
  columns,
  pendingServer,
  pendingAdopt,
  pendingPerHarnessKeys,
  checked,
  group,
  onOpenDetail,
  onToggleChecked,
  onEnableHarness,
  onDisableHarness,
  onAdopt,
  onChooseConfigToAdopt,
  onToggleStar,
  copy,
}: {
  entry: McpInventoryEntryDto;
  projectColumns?: ProjectColumnsModel;
  columns: McpInventoryColumnDto[];
  pendingServer: boolean;
  pendingAdopt: boolean;
  pendingPerHarnessKeys: ReadonlySet<string>;
  checked: boolean;
  group?: McpIdentityGroupDto;
  onOpenDetail: (name: string) => void;
  onToggleChecked: (name: string) => void;
  onEnableHarness: (name: string, harness: string) => void;
  onDisableHarness: (name: string, harness: string) => void;
  onAdopt?: (name: string) => void;
  onChooseConfigToAdopt?: (name: string) => void;
  onToggleStar?: (name: string) => void;
  copy: McpCopy;
}) {
  const coverage = matrixCoverage(entry, columns);
  const isUntracked = entry.kind === "unmanaged";
  const isIdentical = group ? group.identical : true;
  const isRowPending = pendingServer || pendingAdopt;
  const isStarred = (entry.tags || []).some((t) => tagIdentity(t) === "starred");
  const displayTags = (entry.tags || []).filter((t) => tagIdentity(t) !== "starred");

  return (
    <tr className="matrix-table__row" data-checked={checked ? "true" : undefined}>
      <td className="matrix-table__cell matrix-table__cell--checkbox">
        <CardSelectCheckbox
          checked={checked}
          label={checked ? copy.detail.deselect(entry.displayName) : copy.detail.select(entry.displayName)}
          onToggle={() => onToggleChecked(entry.name)}
          disabled={isRowPending}
        />
      </td>
      <td className="matrix-table__cell matrix-table__cell--identity">
        <button
          type="button"
          className="mcp-matrix__server-button"
          aria-label={copy.detail.openDetail(entry.displayName)}
          onClick={() => onOpenDetail(entry.name)}
        >
          <span className="matrix-table__name-row">
            <span className="matrix-table__name-text">{entry.displayName}</span>
            {displayTags.length > 0 ? (
              <div className="matrix-table__tag-pills">
                {displayTags.slice(0, 2).map((tag) => (
                  <span key={tag} className="matrix-table__tag-pill">
                    {tag}
                  </span>
                ))}
                {displayTags.length > 2 ? (
                  <span className="matrix-table__tag-pill matrix-table__tag-pill--more">
                    +{displayTags.length - 2}
                  </span>
                ) : null}
              </div>
            ) : null}
          </span>
          <span className="matrix-table__description">
            {isUntracked
              ? (group
                  ? (group.identical ? copy.detail.review.identical : copy.detail.review.differsAcrossHarnesses)
                  : (entry.spec?.transport ?? "—"))
              : `${entry.name} · ${entry.spec?.transport ?? "—"}`}
          </span>
        </button>
      </td>
      <td className="matrix-table__cell matrix-table__cell--star">
        {onToggleStar ? (
          <button
            type="button"
            className={`skill-star-btn ${isStarred ? "skill-star-btn--active" : ""}`}
            aria-label={isStarred ? `Unstar ${entry.name}` : `Star ${entry.name}`}
            onClick={(e) => {
              e.stopPropagation();
              onToggleStar(entry.name);
            }}
          >
            <Star
              size={14}
              className={`skill-star-icon ${isStarred ? "skill-star-icon--filled" : ""}`}
            />
          </button>
        ) : null}
      </td>
      {columns.map((column) => {
        const cell = matrixCellFor(entry, column, copy);
        return (
          <td key={column.harness} className="matrix-table__cell matrix-table__cell--harness">
            <McpMatrixHarnessCell
              entry={entry}
              column={column}
              cell={cell}
              pending={isRowPending || pendingPerHarnessKeys.has(cell.pendingKey)}
              onOpenDetail={onOpenDetail}
              onEnableHarness={onEnableHarness}
              onDisableHarness={onDisableHarness}
            />
          </td>
        );
      })}
      {projectColumns ? <ProjectColumnCells model={projectColumns} slug={entry.name} installable={false} /> : null}
      <td className="matrix-table__cell matrix-table__cell--compact">
        <McpHarnessLogoStack bindings={entry.sightings} columns={columns} />
      </td>
      <td className="matrix-table__cell matrix-table__cell--coverage">
        {isUntracked ? (
          <button
            type="button"
            className={`action-pill ${isIdentical ? "action-pill--accent" : ""}`}
            disabled={isRowPending}
            title={isIdentical ? copy.detail.review.addTooltip : copy.detail.review.chooseTooltip}
            onClick={() => {
              if (isIdentical) {
                onAdopt?.(entry.name);
              } else {
                onChooseConfigToAdopt?.(entry.name);
              }
            }}
          >
            {pendingAdopt ? (
              <Loader2 size={12} className="card-action-spinner" aria-hidden="true" />
            ) : null}
            {isIdentical ? copy.detail.review.adopt : copy.detail.review.chooseConfigToAdopt}
          </button>
        ) : (
          <span
            className="matrix-table__coverage"
            aria-label={copy.detail.matrix.coverage(coverage.enabled, coverage.writable)}
          >
            <span className="matrix-table__coverage-count">{coverage.enabled}</span>
            <span className="matrix-table__coverage-total" aria-hidden="true">
              {" / "}
              {coverage.writable}
            </span>
          </span>
        )}
      </td>
    </tr>
  );
}

function McpMatrixHarnessCell({
  entry,
  column,
  cell,
  pending,
  onOpenDetail,
  onEnableHarness,
  onDisableHarness,
}: {
  entry: McpInventoryEntryDto;
  column: McpInventoryColumnDto;
  cell: McpMatrixCellModel;
  pending: boolean;
  onOpenDetail: (name: string) => void;
  onEnableHarness: (name: string, harness: string) => void;
  onDisableHarness: (name: string, harness: string) => void;
}) {
  const content = cellContent(column, cell);
  const disabled = pending || cell.action === null;

  const control = cell.action === null ? (
    <MatrixHarnessCellTarget
      state={cell.state}
      ariaLabel={cell.ariaLabel}
      disabled
      title={cell.tooltip}
    >
      {content}
    </MatrixHarnessCellTarget>
  ) : (
    <MatrixHarnessCellTarget
      state={cell.state}
      pending={pending}
      disabled={disabled}
      ariaLabel={cell.ariaLabel}
      title={cell.tooltip}
      onClick={() => {
        if (cell.action === "enable") {
          onEnableHarness(entry.name, column.harness);
        } else if (cell.action === "disable") {
          onDisableHarness(entry.name, column.harness);
        } else {
          onOpenDetail(entry.name);
        }
      }}
    >
      {content}
    </MatrixHarnessCellTarget>
  );

  return <UiTooltip content={cell.tooltip}>{control}</UiTooltip>;
}

function cellContent(column: McpInventoryColumnDto, cell: McpMatrixCellModel) {
  if (cell.state === "unavailable") {
    return <AlertTriangle size={14} aria-hidden="true" />;
  }
  return (
    <MatrixHarnessIcon
      label={column.label}
      logoKey={column.logoKey}
      harness={column.harness}
    />
  );
}
