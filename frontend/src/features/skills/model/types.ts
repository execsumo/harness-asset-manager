import type {
  BulkManageResult as BulkManageResultDto,
  HarnessCell as HarnessCellDto,
  HarnessCellState as HarnessCellStateDto,
  HarnessColumn as HarnessColumnDto,
  SkillRowActionsDto,
  SkillLocation as SkillLocationDto,
  SkillConformanceIssue as SkillConformanceIssueDto,
  SkillMetadataEntry as SkillMetadataEntryDto,
  SkillSourceLinks as SkillSourceLinksDto,
  SkillStatus as SkillStatusDto,
  SkillsSummary as SkillsSummaryDto,
  SkillDetailActionsDto,
  SkillRemoveStatus as SkillRemoveStatusDto,
  SkillSourceStatusDto,
  SkillUpdateStatus as SkillUpdateStatusDto,
  AgentAttachmentDto,
  AttachAgentsResponseDto,
} from "../api/types";

export type SkillStatus = SkillStatusDto;
export type HarnessCellState = HarnessCellStateDto;
export type SkillUpdateStatus = SkillUpdateStatusDto;
export type SkillRemoveStatus = SkillRemoveStatusDto;
export type SkillsSummary = SkillsSummaryDto;
export type HarnessColumn = HarnessColumnDto;
export type HarnessCell = HarnessCellDto;
export type SkillRowActions = SkillRowActionsDto;
export type SkillLocation = SkillLocationDto;
export type SkillSourceLinks = SkillSourceLinksDto;
export type SkillMetadataEntry = SkillMetadataEntryDto;
export type SkillConformanceIssue = SkillConformanceIssueDto;
export type BulkManageResult = BulkManageResultDto;
export type AgentAttachment = AgentAttachmentDto;

export interface SkillListRow {
  skillRef: string;
  name: string;
  /** Package folder name; projects key the same skill by it. The display name can differ. */
  slug?: string | null;
  description: string;
  archived?: boolean;
  displayStatus: SkillStatus;
  tags: string[];
  agents: AgentAttachment[];
  actions: SkillRowActions;
  cells: HarnessCell[];
  /** Exact bindings, including scoped Hermes Bot targets, when the API provides them. */
  linkedTargets?: string[];
  /** Where this skill departs from the Agent Skills spec. Advisory, never blocking. */
  conformance: SkillConformanceIssue[];
}

export interface SkillsWorkspaceData {
  summary: SkillsSummary;
  harnessColumns: HarnessColumn[];
  rows: SkillListRow[];
  /**
   * Every adopted agent, as the attach/detach vocabulary. Deliberately not derived
   * from `row.agents`: that only names agents that already carry a skill, so using
   * it as the popover's options makes the very first attach impossible.
   */
  agentOptions: AgentAttachmentDto[];
}

export interface SkillActions extends SkillDetailActionsDto {
  updateStatus: SkillSourceStatusDto["updateStatus"];
}

export interface SkillDetail {
  skillRef: string;
  name: string;
  description: string;
  archived?: boolean;
  displayStatus: SkillStatus;
  attentionMessage: string | null;
  tags: string[];
  agents: AgentAttachment[];
  actions: SkillActions;
  harnessCells: HarnessCell[];
  /** Exact bindings, including scoped Hermes Bot targets, when the API provides them. */
  linkedTargets?: string[];
  locations: SkillLocation[];
  sourceLinks: SkillSourceLinks | null;
  documentMarkdown: string | null;
  metadata: SkillMetadataEntry[];
  packageFiles: string[];
  conformance: SkillConformanceIssue[];
}

export type AttachAgentsResponse = AttachAgentsResponseDto;
