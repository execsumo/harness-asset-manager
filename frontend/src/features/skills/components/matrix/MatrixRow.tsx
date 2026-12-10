import { tagIdentity } from "../../../../components/tags/tag-identity";
import { Bot, Star } from "lucide-react";

import { CardSelectCheckbox } from "../../../../components/cards/CardSelectCheckbox";
import { OverflowTooltipText } from "../../../../components/ui/OverflowTooltipText";
import { HarnessChipStack } from "../cards/HarnessChipStack";
import { cellActionKey } from "../../model/pending";
import type { CellActionKey } from "../../model/pending";
import type { StructuralSkillAction } from "../../model/pending";
import type {
  HarnessCell as HarnessCellType,
  HarnessColumn,
  SkillListRow,
} from "../../model/types";
import { SkillMatrixHarnessCell } from "./SkillMatrixHarnessCell";
import { ProjectColumnCells, skillProjectSlug, type ProjectColumnsModel } from "../../../projects/public";
import { skillStatusConcept } from "../../../../lib/product-language";
import { agentLabel } from "../../../../lib/agent-label";
import { skillLabels } from "../../model/selectors";
import { hermesBotLabel, hermesBotScopes } from "../../model/hermesTargets";

interface MatrixRowProps {
  row: SkillListRow;
  harnessColumns: HarnessColumn[];
  projectColumns?: ProjectColumnsModel;
  checked: boolean;
  selected: boolean;
  pendingToggleKeys: ReadonlySet<CellActionKey>;
  onOpenSkill: (skillRef: string) => void;
  onToggleChecked: (skillRef: string) => void;
  onToggleCell: (row: SkillListRow, cell: HarnessCellType) => void;
  onToggleStar?: (skillRef: string) => void;
  onManageSkill?: (skillRef: string) => void;
  onToggleAgent?: (agentRef: string) => void;
  showAgents?: boolean;
  pendingStructuralActions?: ReadonlyMap<string, StructuralSkillAction>;
}

function findCell(row: SkillListRow, harness: string): HarnessCellType {
  return (
    row.cells.find((cell) => cell.harness === harness) ?? {
      harness,
      label: harness,
      state: "empty",
      interactive: false,
    }
  );
}

function countEnabled(row: SkillListRow): number {
  let count = 0;
  for (const cell of row.cells) if (cell.state === "enabled") count += 1;
  return count;
}

export function MatrixRow({
  row,
  harnessColumns,
  projectColumns,
  checked,
  selected,
  pendingToggleKeys,
  onOpenSkill,
  onToggleChecked,
  onToggleCell,
  onToggleStar,
  onManageSkill,
  onToggleAgent,
  showAgents = true,
  pendingStructuralActions,
}: MatrixRowProps) {
  const enabledCount = countEnabled(row);
  const totalCount = harnessColumns.length;
  const isUntracked = skillStatusConcept(row.displayStatus) === "needsReview";
  const pendingStructuralAction = pendingStructuralActions?.get(row.skillRef) ?? null;
  const isStarred = (row.tags || []).some((t) => tagIdentity(t) === "starred");
  const displayTags = skillLabels(row);
  const hermesBots = hermesBotScopes(row.linkedTargets).map(hermesBotLabel);

  return (
    <tr
      className="matrix-table__row"
      data-selected={selected ? "true" : undefined}
      data-checked={checked ? "true" : undefined}
    >
      <td className="matrix-table__cell matrix-table__cell--checkbox">
        <CardSelectCheckbox
          checked={checked}
          label={checked ? `Deselect ${row.name}` : `Select ${row.name}`}
          onToggle={() => onToggleChecked(row.skillRef)}
          disabled={pendingStructuralAction !== null}
        />
      </td>

      <td
        className="matrix-table__cell matrix-table__cell--identity"
        onClick={() => onOpenSkill(row.skillRef)}
      >
        <div className="matrix-table__name-row">
          <OverflowTooltipText as="span" className="matrix-table__name-text">
            {row.name}
          </OverflowTooltipText>
          <div className="matrix-table__tag-pills">
            {!displayTags.length && <span className="matrix-table__tag-pill matrix-table__tag-pill--unlabeled">Unlabeled</span>}
            {displayTags.slice(0, 2).map((tag) => (
              <span key={tag} className="matrix-table__tag-pill">
                {tag}
              </span>
            ))}
            {displayTags.length > 2 ? (
              <span className="matrix-table__tag-pill">
                +{displayTags.length - 2}
              </span>
            ) : null}
          </div>
          {showAgents && (row.agents || []).length > 0 ? (
            <div className="matrix-table__tag-pills">
              {(row.agents || []).slice(0, 2).map((agent) => (
                <span 
                  key={agent.ref} 
                  className="matrix-table__tag-pill" 
                  onClick={(e) => {
                    e.stopPropagation();
                    if (onToggleAgent) onToggleAgent(agent.ref);
                  }}
                  style={{ cursor: onToggleAgent ? 'pointer' : 'default' }}
                >
                  <Bot size={12} style={{ marginRight: '4px', display: 'inline-block', verticalAlign: 'text-bottom' }} />
                  {agentLabel(agent)}
                </span>
              ))}
              {(row.agents || []).length > 2 ? (
                <span className="matrix-table__tag-pill">+{(row.agents || []).length - 2} agents</span>
              ) : null}
            </div>
          ) : null}
        </div>
        {row.description ? (
          <OverflowTooltipText as="p" className="matrix-table__description">
            {row.description}
          </OverflowTooltipText>
        ) : null}
        {hermesBots.length > 0 ? (
          <div
            className="matrix-table__description"
            aria-label={`Hermes Bots: ${hermesBots.join(", ")}`}
          >
            Hermes Bots: {hermesBots.join(", ")}
          </div>
        ) : null}
      </td>

      <td className="matrix-table__cell matrix-table__cell--star">
        {onToggleStar ? (
          <button
            type="button"
            className={`skill-star-btn ${isStarred ? "skill-star-btn--active" : ""}`}
            aria-label={isStarred ? `Unstar ${row.name}` : `Star ${row.name}`}
            onClick={(e) => {
              e.stopPropagation();
              onToggleStar(row.skillRef);
            }}
          >
            <Star
              size={14}
              className={`skill-star-icon ${isStarred ? "skill-star-icon--filled" : ""}`}
            />
          </button>
        ) : null}
      </td>

      {harnessColumns.map((column) => {
        const cell = findCell(row, column.harness);
        const pending = pendingToggleKeys.has(cellActionKey(row.skillRef, cell.harness));
        return (
          <td key={column.harness} className="matrix-table__cell matrix-table__cell--harness">
            <SkillMatrixHarnessCell
              cell={cell}
              skillName={row.name}
              pending={pending}
              untracked={isUntracked}
              onOpenSkill={() => onOpenSkill(row.skillRef)}
              onToggle={(next) => onToggleCell(row, next)}
            />
          </td>
        );
      })}

      {projectColumns ? <ProjectColumnCells model={projectColumns} slug={skillProjectSlug(row)} installable={!row.archived && !isUntracked} /> : null}

      <td className="matrix-table__cell matrix-table__cell--compact">
        <HarnessChipStack cells={row.cells} />
      </td>

      <td className="matrix-table__cell matrix-table__cell--coverage">
        {isUntracked ? (
          <button
            type="button"
            className="action-pill action-pill--accent permission-adopt-btn"
            disabled={!row.actions.canManage || pendingStructuralAction !== null}
            onClick={() => onManageSkill?.(row.skillRef)}
          >
            {pendingStructuralAction === "manage" ? <span className="card-action-spinner" aria-hidden="true" /> : null}
            Adopt
          </button>
        ) : (
          <span className="matrix-table__coverage" aria-label={`Active on ${enabledCount} of ${totalCount} harnesses`}>
            <span className="matrix-table__coverage-count">{enabledCount}</span>
            <span className="matrix-table__coverage-total" aria-hidden="true">
              {" / "}
              {totalCount}
            </span>
          </span>
        )}
      </td>
    </tr>
  );
}
