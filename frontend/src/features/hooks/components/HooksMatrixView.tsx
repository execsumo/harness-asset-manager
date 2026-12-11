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
import { OverflowTooltipText } from "../../../components/ui/OverflowTooltipText";
import { UiTooltip } from "../../../components/ui/UiTooltip";
import {
  arrangeMatrixRows, isProjectSortKey, projectMatrixMinWidth, ProjectColumnCells, ProjectColumnHeaders, ProjectOnlyMatrixRow,
  type ProjectColumnsModel, type ProjectOnlyEntry, type ProjectSortKey,
} from "../../projects/public";
import type { HookInventoryColumnDto, HookInventoryEntryDto } from "../api/management-types";
import { useHooksCopy, type HooksCopy } from "../i18n";
import {
  hooksSortKeysEqual,
  matrixCellFor,
  matrixColumns,
  matrixCoverage,
  sortHooksRows,
  type HooksMatrixCellModel,
  type HooksSortKey,
  type HooksSortState,
} from "../model/selectors";
import { HooksHarnessLogoStack } from "./HooksHarnessLogoStack";

interface HooksMatrixViewProps {
  projectColumns?: ProjectColumnsModel;
  projectOnly?: readonly ProjectOnlyEntry[];
  entries: HookInventoryEntryDto[];
  columns: HookInventoryColumnDto[];
  pendingHookKeys: ReadonlySet<string>;
  pendingPerHarnessKeys: ReadonlySet<string>;
  checkedIds: ReadonlySet<string>;
  onOpenDetail: (id: string) => void;
  onToggleChecked: (id: string) => void;
  onEnableHarness: (id: string, harness: string) => void;
  onDisableHarness: (id: string, harness: string) => void;
  onAdopt: (id: string) => void;
  onToggleStar?: (id: string) => void;
  starredFilterActive?: boolean;
  onToggleStarredFilter?: () => void;
}

type MatrixSortKey = HooksSortKey | ProjectSortKey;
type MatrixSortState = { key: MatrixSortKey; direction: HooksSortState["direction"] };

function matrixKeysEqual(a: MatrixSortKey, b: MatrixSortKey): boolean {
  if (isProjectSortKey(a)) return isProjectSortKey(b) && a.project === b.project;
  return !isProjectSortKey(b) && hooksSortKeysEqual(a, b);
}

const INITIAL_SORT: MatrixSortState = { key: "name", direction: "asc" };

export function HooksMatrixView({
  projectColumns,
  projectOnly = [],
  entries,
  columns,
  pendingHookKeys,
  pendingPerHarnessKeys,
  checkedIds,
  onOpenDetail,
  onToggleChecked,
  onEnableHarness,
  onDisableHarness,
  onAdopt,
  onToggleStar,
  starredFilterActive = false,
  onToggleStarredFilter,
}: HooksMatrixViewProps) {
  const copy = useHooksCopy();
  const displayColumns = matrixColumns({ columns });
  const [sort, setSort] = useState<MatrixSortState>(INITIAL_SORT);
  const sortedEntries = useMemo(
    () => isProjectSortKey(sort.key) ? entries : sortHooksRows(entries, columns, { key: sort.key, direction: sort.direction }, copy),
    [entries, columns, sort, copy],
  );
  const arranged = projectColumns
    ? arrangeMatrixRows(sortedEntries, (entry) => entry.displayName || entry.id, (entry) => entry.id, projectOnly, sort, projectColumns)
    : sortedEntries.map((entry) => ({ kind: "user" as const, entry }));
  const selectableEntries = sortedEntries.filter(
    (entry) => !pendingHookKeys.has(entry.id),
  );
  const selectedSelectableCount = selectableEntries.filter((entry) => checkedIds.has(entry.id)).length;

  const toggleAll = () => {
    const shouldSelect = selectedSelectableCount !== selectableEntries.length;
    for (const entry of selectableEntries) {
      if (checkedIds.has(entry.id) !== shouldSelect) onToggleChecked(entry.id);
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
      ariaLabel="Hooks harness matrix"
      minWidth={projectMatrixMinWidth(projectColumns, displayColumns.length, 236)}
      harnessColumnWidth="52px"
      compactColumnWidth="140px"
      coverageColumnWidth="96px"
    >
      <thead className="matrix-table__head">
        <tr>
          <th className="matrix-table__th matrix-table__th--checkbox">
            <SelectAllCheckbox
              selectedCount={selectedSelectableCount}
              totalCount={selectableEntries.length}
              onToggle={toggleAll}
              label="visible hooks"
            />
          </th>
          <MatrixSortableHeader
            label="Hook"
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
            const key: HooksSortKey = { harness: column.harness };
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
          <th className="matrix-table__th matrix-table__th--compact" aria-label="Harnesses">
            Harnesses
          </th>
          <MatrixSortableHeader
            label="Active"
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
          return (
            <HooksMatrixRow
              key={`user:${entry.id}`}
              entry={entry}
              projectColumns={projectColumns}
              columns={displayColumns}
              pendingHook={pendingHookKeys.has(entry.id)}
              pendingPerHarnessKeys={pendingPerHarnessKeys}
              checked={checkedIds.has(entry.id)}
              onOpenDetail={onOpenDetail}
              onToggleChecked={onToggleChecked}
              onEnableHarness={onEnableHarness}
              onDisableHarness={onDisableHarness}
              onAdopt={onAdopt}
              onToggleStar={onToggleStar}
              copy={copy}
            />
          );
        })}
      </tbody>
    </MatrixTable>
  );
}

function HooksMatrixRow({
  entry,
  projectColumns,
  columns,
  pendingHook,
  pendingPerHarnessKeys,
  checked,
  onOpenDetail,
  onToggleChecked,
  onEnableHarness,
  onDisableHarness,
  onAdopt,
  onToggleStar,
  copy,
}: {
  entry: HookInventoryEntryDto;
  projectColumns?: ProjectColumnsModel;
  columns: HookInventoryColumnDto[];
  pendingHook: boolean;
  pendingPerHarnessKeys: ReadonlySet<string>;
  checked: boolean;
  onOpenDetail: (id: string) => void;
  onToggleChecked: (id: string) => void;
  onEnableHarness: (id: string, harness: string) => void;
  onDisableHarness: (id: string, harness: string) => void;
  onAdopt: (id: string) => void;
  onToggleStar?: (id: string) => void;
  copy: HooksCopy;
}) {
  const coverage = matrixCoverage(entry, columns);
  const isUntracked = entry.kind === "unmanaged";
  const isStarred = (entry.tags || []).some((t) => tagIdentity(t) === "starred");
  const displayTags = (entry.tags || []).filter((t) => tagIdentity(t) !== "starred");

  return (
    <tr className="matrix-table__row" data-checked={checked ? "true" : undefined}>
      <td className="matrix-table__cell matrix-table__cell--checkbox">
        <CardSelectCheckbox
          checked={checked}
          label={checked ? copy.detail.deselect(entry.displayName) : copy.detail.select(entry.displayName)}
          onToggle={() => onToggleChecked(entry.id)}
          disabled={pendingHook}
        />
      </td>
      <td
        className="matrix-table__cell matrix-table__cell--identity"
        onClick={() => onOpenDetail(entry.id)}
      >
        <div className="matrix-table__name-row">
          <OverflowTooltipText as="span" className="matrix-table__name-text">
            {entry.spec?.event ?? entry.displayName}
          </OverflowTooltipText>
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
        </div>
        <OverflowTooltipText as="p" className="matrix-table__description">
          <code>{entry.spec?.command ?? "—"}</code>
        </OverflowTooltipText>
      </td>
      <td className="matrix-table__cell matrix-table__cell--star">
        {onToggleStar ? (
          <button
            type="button"
            className={`skill-star-btn ${isStarred ? "skill-star-btn--active" : ""}`}
            aria-label={isStarred ? `Unstar ${entry.id}` : `Star ${entry.id}`}
            onClick={(e) => {
              e.stopPropagation();
              onToggleStar(entry.id);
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
            <HooksMatrixHarnessCell
              entry={entry}
              column={column}
              cell={cell}
              pending={pendingHook || pendingPerHarnessKeys.has(cell.pendingKey)}
              onOpenDetail={onOpenDetail}
              onEnableHarness={onEnableHarness}
              onDisableHarness={onDisableHarness}
            />
          </td>
        );
      })}
      {projectColumns ? <ProjectColumnCells model={projectColumns} slug={entry.id} installable={false} /> : null}
      <td className="matrix-table__cell matrix-table__cell--compact">
        <HooksHarnessLogoStack bindings={entry.sightings} columns={columns} />
      </td>
      <td className="matrix-table__cell matrix-table__cell--coverage">
        {isUntracked ? (
          <button
            type="button"
            className="action-pill action-pill--accent permission-adopt-btn"
            disabled={pendingHook}
            onClick={() => onAdopt(entry.id)}
          >
            {pendingHook ? <Loader2 size={12} className="card-action-spinner" aria-hidden="true" /> : null}
            {copy.inUse.adopt}
          </button>
        ) : (
          <span
            className="matrix-table__coverage"
            aria-label={`Coverage: ${coverage.enabled} / ${coverage.writable}`}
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

function HooksMatrixHarnessCell({
  entry,
  column,
  cell,
  pending,
  onOpenDetail,
  onEnableHarness,
  onDisableHarness,
}: {
  entry: HookInventoryEntryDto;
  column: HookInventoryColumnDto;
  cell: HooksMatrixCellModel;
  pending: boolean;
  onOpenDetail: (id: string) => void;
  onEnableHarness: (id: string, harness: string) => void;
  onDisableHarness: (id: string, harness: string) => void;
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
          onEnableHarness(entry.id, column.harness);
        } else if (cell.action === "disable") {
          onDisableHarness(entry.id, column.harness);
        } else {
          onOpenDetail(entry.id);
        }
      }}
    >
      {content}
    </MatrixHarnessCellTarget>
  );

  return <UiTooltip content={cell.tooltip}>{control}</UiTooltip>;
}

function cellContent(column: HookInventoryColumnDto, cell: HooksMatrixCellModel) {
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
