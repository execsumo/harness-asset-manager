import { fetchUserStoreRead, userReadPath, userStoreWriteOptions, type UserStoreRead } from "../../../api/snapshot";
import {
  ApiError,
  LONG_RUNNING_TIMEOUT_MS,
  authHeaders,
  deleteJson,
  fetchJson,
  postJson,
  putJson,
} from "../../../api/http";
import { apiPath } from "../../../api/paths";
import type {
  AgentInventoryDto,
  AgentCreateRequest,
  AgentUpdateRequest,
  AgentAdoptConflict,
  AdoptAllResponse,
  AgentDetailDto,
  HermesOptionsDto,
} from "./types";

export async function fetchHermesOptions(snapshot = false, signal?: AbortSignal): Promise<HermesOptionsDto> {
  return fetchJson<HermesOptionsDto>(userReadPath("/agents/hermes-options", snapshot), { signal });
}

export async function fetchAgentsInventory(includeArchived = false, snapshot = false, signal?: AbortSignal): Promise<AgentInventoryDto> {
  return fetchJson<AgentInventoryDto>(userReadPath("/agents", snapshot, includeArchived), { signal });
}

export async function fetchAgentDetail(ref: string, snapshot = false, signal?: AbortSignal): Promise<AgentDetailDto & UserStoreRead> {
  return fetchUserStoreRead<AgentDetailDto>(`/agents/${ref}`, { snapshot, signal });
}

export async function createAgent(
  request: AgentCreateRequest,
): Promise<AgentDetailDto> {
  return postJson<AgentDetailDto>("/agents", request);
}

export async function updateAgent({
  ref,
  request,
  userStoreRevision,
}: {
  ref: string;
  request: AgentUpdateRequest;
  userStoreRevision?: string | null;
}): Promise<AgentDetailDto> {
  return putJson<AgentDetailDto>(`/agents/${ref}`, request, userStoreWriteOptions(userStoreRevision));
}

export async function adoptAgent(
  ref: string,
  onConflict?: "keep_store" | "replace_store",
): Promise<void | AgentAdoptConflict> {
  const body = onConflict ? { onConflict } : undefined;
  const response = await fetch(apiPath(`/agents/${ref}/adopt`), {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: body ? JSON.stringify(body) : undefined,
  });
  if (response.status === 409) {
    return (await response.json()) as AgentAdoptConflict;
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    const message =
      payload && typeof payload === "object" && typeof payload.error === "string"
        ? payload.error
        : "Failed to adopt agent";
    const code =
      payload && typeof payload === "object" && typeof payload.code === "string"
        ? payload.code
        : response.status === 404
          ? "not_found"
          : "request_failed";
    throw new ApiError(message, code, response.status);
  }
}

export async function adoptAllAgents(): Promise<AdoptAllResponse> {
  return postJson<AdoptAllResponse>("/agents/adopt-all", undefined, {
    timeoutMs: LONG_RUNNING_TIMEOUT_MS,
  });
}

export async function deleteAgent(ref: string): Promise<void> {
  await deleteJson<void>(`/agents/${ref}`);
}

export async function enableAgent(ref: string, harness: string): Promise<void> {
  await postJson<void>(`/agents/${ref}/enable`, { harness });
}

export async function disableAgent(ref: string, harness: string): Promise<void> {
  await postJson<void>(`/agents/${ref}/disable`, { harness });
}

export async function setAgentHarnesses(ref: string, harnesses: string[]): Promise<void> {
  await postJson<void>(`/agents/${ref}/set-harnesses`, { harnesses });
}

export async function setAgentTags(ref: string, tags: string[]): Promise<{ tags: string[] }> {
  return putJson<{ tags: string[] }>(`/agents/${ref}/tags`, { tags });
}

export async function unmanageAgent(ref: string): Promise<void> {
  await postJson<void>(`/agents/${ref}/unmanage`, {});
}


export async function setAgentArchived(ref: string, archived: boolean): Promise<void> {
  await postJson<void>(`/agents/${ref}/${archived ? "archive" : "unarchive"}`);
}
