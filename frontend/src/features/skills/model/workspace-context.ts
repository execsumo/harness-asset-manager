import type { BulkManageResult } from "../api/types";
import { useOutletContext } from "react-router-dom";

import type { MultiSelectAction } from "../../../components/BulkActionBar";
import type { BulkSkillsAction, CellActionKey, StructuralSkillAction } from "./pending";
import type { HarnessCell, SkillListRow, SkillsWorkspaceData, AttachAgentsResponse } from "./types";

export type { MultiSelectAction };

export type SetAllHarnessesTarget = "enabled" | "disabled";

export interface SetAllHarnessesFailure {
  harness: string;
  error: Error;
}

export interface SetAllHarnessesResult {
  succeeded: string[];
  failed: SetAllHarnessesFailure[];
}

export interface SkillsWorkspaceContextValue {
  data: SkillsWorkspaceData | null;
  hasData: boolean;
  isInitialLoading: boolean;
  status: "loading" | "ready" | "error";
  errorMessage: string;
  pendingToggleKeys: ReadonlySet<CellActionKey>;
  pendingStructuralActions: ReadonlyMap<string, StructuralSkillAction>;
  pendingBulkAction: BulkSkillsAction | null;
  selectedSkillRef: string | null;
  multiSelectedRefs: ReadonlySet<string>;
  multiSelectPending: MultiSelectAction | null;
  onManageAll: () => Promise<BulkManageResult>;
  onManageSkill: (skillRef: string, reportError?: boolean) => Promise<void>;
  onOpenSkill: (skillRef: string) => void;
  onToggleCell: (row: SkillListRow, cell: HarnessCell) => void;
  onToggleMultiSelect: (skillRef: string) => void;
  onClearMultiSelect: () => void;
  onMultiSelectEnableAll: () => Promise<void>;
  onMultiSelectDisableAll: () => Promise<void>;
  onMultiSelectEnableHarness: (harness: string) => Promise<void>;
  onMultiSelectDisableHarness: (harness: string) => Promise<void>;
  onMultiSelectDelete: (skillRefs: readonly string[]) => Promise<ReadonlySet<string>>;
  onRetainMultiSelect: (visibleRefs: ReadonlySet<string>) => void;
  onMultiSelectStar: () => Promise<void>;
  onMultiSelectTag: (tags: string[]) => Promise<void>;
  onMultiSelectAgent: (agentRefs: string[], mode: "attach" | "detach") => Promise<void>;
  attachAgentsState: {
    skillRefs: string[];
    agentRefs: string[];
    mode: "attach" | "detach";
    projection: AttachAgentsResponse;
  } | null;
  onConfirmAttachAgents: () => Promise<void>;
  onCancelAttachAgents: () => void;
  onToggleStar: (skillRef: string) => Promise<void>;
  onSetTags: (skillRef: string, tags: string[]) => Promise<void>;
  onSetSkillAllHarnesses: (skillRef: string, target: SetAllHarnessesTarget) => Promise<SetAllHarnessesResult>;
  onSetManySkillsAllHarnesses: (
    skillRefs: string[],
    target: SetAllHarnessesTarget,
  ) => Promise<Map<string, SetAllHarnessesResult>>;
  onUpdateSkill: (skillRef: string) => Promise<void>;
  onRemoveSkill: (skillRef: string) => Promise<void>;
  onDeleteSkill: (skillRef: string) => Promise<void>;
}

export function useSkillsWorkspace(): SkillsWorkspaceContextValue {
  return useOutletContext<SkillsWorkspaceContextValue>();
}
