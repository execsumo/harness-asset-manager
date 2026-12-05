import { fetchUserStoreRead, userReadPath, userStoreWriteOptions, type UserStoreRead } from "../../../api/snapshot";
import type {
  BulkManageResult,
  CreateSkillRequest,
  CreateSkillResponseDto,
  DisableSkillRequest,
  EnableSkillRequest,
  OkResponse,
  SetSkillHarnessesRequest,
  SetSkillHarnessesResultDto,
  SetSkillTagsRequest,
  SkillDetailDto,
  SkillsPageDto,
  SkillSourceStatusDto,
  SkillTagsResponse,
  UpdateSkillDocumentRequest,
  AttachAgentsRequestDto,
  AttachAgentsResponseDto,
} from "./types";
import { LONG_RUNNING_TIMEOUT_MS, fetchJson, postJson, putJson } from "../../../api/http";

export async function fetchSkillsPage(includeArchived = false, snapshot = false, signal?: AbortSignal): Promise<SkillsPageDto> {
  return fetchJson<SkillsPageDto>(userReadPath("/skills", snapshot, includeArchived), { signal });
}

export async function createSkill(request: CreateSkillRequest): Promise<CreateSkillResponseDto> {
  return postJson<CreateSkillResponseDto>("/skills", request);
}

export async function fetchSkillDetail(skillRef: string, snapshot = false, signal?: AbortSignal): Promise<SkillDetailDto & UserStoreRead> {
  return fetchUserStoreRead<SkillDetailDto>(`/skills/${encodeURIComponent(skillRef)}`, { snapshot, signal });
}

export async function setSkillTags(
  skillRef: string,
  tags: string[],
): Promise<SkillTagsResponse> {
  const body: SetSkillTagsRequest = { tags };
  return putJson<SkillTagsResponse>(`/skills/${encodeURIComponent(skillRef)}/tags`, body);
}

export async function updateSkillDocument(
  skillRef: string,
  body: UpdateSkillDocumentRequest,
  userStoreRevision?: string | null,
): Promise<OkResponse> {
  return putJson<OkResponse>(`/skills/${encodeURIComponent(skillRef)}/document`, body, userStoreWriteOptions(userStoreRevision));
}

export async function fetchSkillSourceStatus(skillRef: string, snapshot = false, signal?: AbortSignal): Promise<SkillSourceStatusDto> {
  return fetchJson<SkillSourceStatusDto>(userReadPath(`/skills/${encodeURIComponent(skillRef)}/source-status`, snapshot), { signal });
}

export async function enableSkill(skillRef: string, harness: string): Promise<OkResponse> {
  const body: EnableSkillRequest = { harness };
  return postJson<OkResponse>(`/skills/${encodeURIComponent(skillRef)}/enable`, body);
}

export async function disableSkill(skillRef: string, harness: string): Promise<OkResponse> {
  const body: DisableSkillRequest = { harness };
  return postJson<OkResponse>(`/skills/${encodeURIComponent(skillRef)}/disable`, body);
}

export async function setSkillHarnesses(
  skillRef: string,
  target: "enabled" | "disabled",
): Promise<SetSkillHarnessesResultDto> {
  const body: SetSkillHarnessesRequest = { target };
  return postJson<SetSkillHarnessesResultDto>(
    `/skills/${encodeURIComponent(skillRef)}/set-harnesses`,
    body,
  );
}

export async function manageSkill(skillRef: string): Promise<OkResponse> {
  return postJson<OkResponse>(`/skills/${encodeURIComponent(skillRef)}/manage`);
}

export async function updateSkill(skillRef: string): Promise<OkResponse> {
  return postJson<OkResponse>(`/skills/${encodeURIComponent(skillRef)}/update`);
}

export async function unmanageSkill(skillRef: string): Promise<OkResponse> {
  return postJson<OkResponse>(`/skills/${encodeURIComponent(skillRef)}/unmanage`);
}

export async function deleteSkill(skillRef: string): Promise<OkResponse> {
  return postJson<OkResponse>(`/skills/${encodeURIComponent(skillRef)}/delete`);
}

export async function manageAllSkills(): Promise<BulkManageResult> {
  const result = await postJson<BulkManageResult>("/skills/manage-all", undefined, {
    timeoutMs: LONG_RUNNING_TIMEOUT_MS,
  });
  if (!result.ok) {
    const firstFailure = result.failures[0];
    throw new Error(firstFailure?.error ?? "Unable to manage all eligible skills.");
  }
  return result;
}

export async function attachAgents(
  request: AttachAgentsRequestDto,
): Promise<AttachAgentsResponseDto> {
  return postJson<AttachAgentsResponseDto>("/skills/attach-agents", request);
}

export async function setSkillArchived(skillRef: string, archived: boolean): Promise<OkResponse> {
  return postJson<OkResponse>(`/skills/${encodeURIComponent(skillRef)}/${archived ? "archive" : "unarchive"}`);
}
