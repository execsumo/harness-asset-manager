import { useMemo, useState } from "react";
import { Star } from "lucide-react";

import { SelectAllCheckbox } from "../../../../components/cards/CardSelectCheckbox";
import {
  MatrixHarnessIcon,
  MatrixSortableHeader,
  MatrixTable,
} from "../../../../components/matrix";
import { UiTooltip } from "../../../../components/ui/UiTooltip";
import {
  arrangeMatrixRows, isProjectSortKey, matrixSelection, projectMatrixMinWidth, skillProjectSlug, ProjectColumnHeaders, ProjectOnlyMatrixRow,
  type ProjectColumnsModel, type ProjectOnlyEntry, type ProjectSortKey, type ProjectRowSelection,
} from "../../../projects/public";
import { MatrixRow } from "./MatrixRow";
import { sortRows, sortKeysEqual, type SortKey, type SortState } from "../../model/sortRows";
import type { CellActionKey } from "../../model/pending";
import type { HarnessCell, HarnessColumn, SkillListRow } from "../../model/types";
import type { StructuralSkillAction } from "../../model/pending";

interface MatrixViewProps {
  projectColumns?: ProjectColumnsModel;
  projectOnly?: readonly ProjectOnlyEntry[];
  projectSelection?: ProjectRowSelection;
  projectScope?: boolean;
  rows: SkillListRow[];
  harnessColumns: HarnessColumn[];
  checkedRefs: ReadonlySet<string>;
  selectedSkillRef: string | null;
  pendingToggleKeys: ReadonlySet<CellActionKey>;
  onOpenSkill: (skillRef: string) => void;
  onToggleChecked: (skillRef: string) => void;
  onToggleCell: (row: SkillListRow, cell: HarnessCell) => void;
  onToggleStar?: (skillRef: string) => void;
  onManageSkill?: (skillRef: string) => void;
  onToggleAgent?: (agentRef: string) => void;
  showAgents?: boolean;
  pendingStructuralActions?: ReadonlyMap<string, StructuralSkillAction>;
  starredFilterActive?: boolean;
  onToggleStarredFilter?: () => void;
}

type MatrixSortState = { key: SortState["key"] | ProjectSortKey; direction: SortState["direction"] };

const INITIAL_SORT: MatrixSortState = { key: "name", direction: "asc" };

const NO_PROJECT_ROWS: readonly ProjectOnlyEntry[] = [];

function matrixKeysEqual(left: MatrixSortState["key"], right: MatrixSortState["key"]): boolean {
  if (isProjectSortKey(left) || isProjectSortKey(right)) {
    return isProjectSortKey(left) && isProjectSortKey(right) && left.project === right.project;
  }
  return sortKeysEqual(left, right);
}

export function MatrixView({
  projectColumns,
  projectOnly = NO_PROJECT_ROWS,
  projectSelection,
  projectScope = false,
  rows,
  harnessColumns,
  checkedRefs,
  selectedSkillRef,
  pendingToggleKeys,
  onOpenSkill,
  onToggleChecked,
  onToggleCell,
  onToggleStar,
  onManageSkill,
  onToggleAgent,
  showAgents = true,
  pendingStructuralActions,
  starredFilterActive = false,
  onToggleStarredFilter,
}: MatrixViewProps) {
  const [sort, setSort] = useState<MatrixSortState>(INITIAL_SORT);

  const sortedRows = useMemo(
    () => (isProjectSortKey(sort.key) ? rows : sortRows(rows, { key: sort.key, direction: sort.direction })),
    [rows, sort],
  );
  const arranged = projectColumns
    ? arrangeMatrixRows(sortedRows, (row) => row.name, skillProjectSlug, projectOnly, sort, projectColumns)
    : sortedRows.map((row) => ({ kind: "user" as const, entry: row, name: row.name, slug: skillProjectSlug(row) }));
  // The header acts on one scope at a time; either kind can still be selected individually.
  const selectableRows = sortedRows.filter(
    (row) => !pendingStructuralActions?.has(row.skillRef),
  );
  const selectProjects = projectScope || (sortedRows.length === 0 && projectOnly.length > 0);
  const allSelection = matrixSelection(selectProjects ? [] : selectableRows.map((row) => row.skillRef),
    checkedRefs, onToggleChecked, selectProjects ? projectSelection : undefined);
  const selectionLabel = selectProjects ? "visible project skills" : projectOnly.length > 0 ? "visible User skills" : "visible skills";

  const requestSort = (key: SortKey | ProjectSortKey) => {
    setSort((current) => {
      if (matrixKeysEqual(current.key, key)) {
        return { key, direction: current.direction === "asc" ? "desc" : "asc" };
      }
      return { key, direction: "asc" };
    });
  };

  return (
    <MatrixTable
      ariaLabel="Skills harness matrix"
      minWidth={projectMatrixMinWidth(projectColumns, harnessColumns.length, 96)}
      harnessColumnWidth="52px"
      compactColumnWidth="140px"
      coverageColumnWidth="96px"
    >
      <thead className="matrix-table__head">
        <tr>
          <th className="matrix-table__th matrix-table__th--checkbox">
            <SelectAllCheckbox
              {...allSelection}
              label={selectionLabel}
            />
          </th>
          <MatrixSortableHeader
            label="Skill"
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
          {harnessColumns.map((column) => {
            const key: SortKey = { harness: column.harness };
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
        {arranged.map((item) => item.kind === "project" && projectColumns ? (
          <ProjectOnlyMatrixRow key={`project:${item.entry.slug}`} model={projectColumns} entry={item.entry}
            harnessCount={harnessColumns.length} selection={projectSelection} />
        ) : item.kind === "user" ? (
          <MatrixRow
            key={item.entry.skillRef}
            row={item.entry}
            harnessColumns={harnessColumns}
            projectColumns={projectColumns}
            checked={checkedRefs.has(item.entry.skillRef)}
            selected={item.entry.skillRef === selectedSkillRef}
            pendingToggleKeys={pendingToggleKeys}
            onOpenSkill={onOpenSkill}
            onToggleChecked={onToggleChecked}
            onToggleCell={onToggleCell}
            onToggleStar={onToggleStar}
            onManageSkill={onManageSkill}
            onToggleAgent={onToggleAgent}
            showAgents={showAgents}
            pendingStructuralActions={pendingStructuralActions}
          />
        ) : null)}
      </tbody>
    </MatrixTable>
  );
}
