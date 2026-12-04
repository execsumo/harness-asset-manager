import { ProjectTableRows, type ProjectTableEntry } from "../../../projects/ProjectWorkspace";
import { useMemo, useState } from "react";
import { Star } from "lucide-react";

import { SelectAllCheckbox } from "../../../../components/cards/CardSelectCheckbox";
import {
  MatrixHarnessIcon,
  MatrixSortableHeader,
  MatrixTable,
} from "../../../../components/matrix";
import { UiTooltip } from "../../../../components/ui/UiTooltip";
import { MatrixRow } from "./MatrixRow";
import { sortRows, sortKeysEqual, type SortKey, type SortState } from "../../model/sortRows";
import type { CellActionKey } from "../../model/pending";
import type { HarnessCell, HarnessColumn, SkillListRow } from "../../model/types";
import type { StructuralSkillAction } from "../../model/pending";

interface MatrixViewProps {
  projectRows?: ProjectTableEntry[];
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

const INITIAL_SORT: SortState = { key: "name", direction: "asc" };

export function MatrixView({
  projectRows = [],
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
  const [sort, setSort] = useState<SortState>(INITIAL_SORT);

  const sortedRows = useMemo(() => sortRows(rows, sort), [rows, sort]);
  // Every visible row participates in selection. Bulk actions decide which
  // selected rows they can act on rather than hiding rows from select-all.
  const selectableRows = sortedRows.filter(
    (row) => !pendingStructuralActions?.has(row.skillRef),
  );
  const selectedSelectableCount = selectableRows.filter((row) => checkedRefs.has(row.skillRef)).length;

  const toggleAll = () => {
    const shouldSelect = selectedSelectableCount !== selectableRows.length;
    for (const row of selectableRows) {
      if (checkedRefs.has(row.skillRef) !== shouldSelect) onToggleChecked(row.skillRef);
    }
  };

  const requestSort = (key: SortKey) => {
    setSort((current) => {
      if (sortKeysEqual(current.key, key)) {
        return { key, direction: current.direction === "asc" ? "desc" : "asc" };
      }
      return { key, direction: "asc" };
    });
  };

  return (
    <MatrixTable
      ariaLabel="Skills harness matrix"
      harnessColumnWidth="52px"
      compactColumnWidth="140px"
      coverageColumnWidth="96px"
    >
      <thead className="matrix-table__head">
        <tr>
          <th className="matrix-table__th matrix-table__th--checkbox">
            <SelectAllCheckbox
              selectedCount={selectedSelectableCount}
              totalCount={selectableRows.length}
              onToggle={toggleAll}
              label="visible skills"
            />
          </th>
          <MatrixSortableHeader
            label="Skill"
            align="identity"
            active={sortKeysEqual(sort.key, "name")}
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
                active={sortKeysEqual(sort.key, key)}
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
          <th className="matrix-table__th matrix-table__th--compact" aria-label="Harnesses">
            Harnesses
          </th>
          <MatrixSortableHeader
            label="Active"
            align="end"
            active={sortKeysEqual(sort.key, "coverage")}
            direction={sort.direction}
            onClick={() => requestSort("coverage")}
          />
        </tr>
      </thead>
      <tbody>
        {sortedRows.map((row) => (
          <MatrixRow
            key={row.skillRef}
            row={row}
            harnessColumns={harnessColumns}
            checked={checkedRefs.has(row.skillRef)}
            selected={row.skillRef === selectedSkillRef}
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
        ))}
        <ProjectTableRows rows={projectRows} columns={harnessColumns.length + 4} />
      </tbody>
    </MatrixTable>
  );
}
