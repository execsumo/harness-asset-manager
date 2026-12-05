import { fetchUserStoreRead, userStoreWriteOptions, type UserStoreRead } from "../../../api/snapshot";
import { deleteJson, postJson, putJson } from "../../../api/http";
import type {
  SlashCommandDeleteResponse,
  SlashCommandImportRequest,
  SlashCommandListDto,
  SlashCommandMutationRequest,
  SlashCommandMutationResponse,
  SlashCommandResolveRequest,
  SlashCommandUpdateRequest,
  SlashSyncRequest,
} from "./types";

export async function fetchSlashCommands(includeArchived = false, snapshot = false, signal?: AbortSignal): Promise<SlashCommandListDto & UserStoreRead> {
  return fetchUserStoreRead<SlashCommandListDto>("/slash-commands", { snapshot, includeArchived, signal });
}

export async function createSlashCommand(
  body: SlashCommandMutationRequest,
): Promise<SlashCommandMutationResponse> {
  return postJson<SlashCommandMutationResponse>("/slash-commands", body);
}

export async function updateSlashCommand(
  name: string,
  body: SlashCommandUpdateRequest,
  userStoreRevision?: string | null,
): Promise<SlashCommandMutationResponse> {
  return putJson<SlashCommandMutationResponse>(
    `/slash-commands/${encodeURIComponent(name)}`,
    body,
    userStoreWriteOptions(userStoreRevision),
  );
}

export async function syncSlashCommand(
  name: string,
  body: SlashSyncRequest,
): Promise<SlashCommandMutationResponse> {
  return postJson<SlashCommandMutationResponse>(
    `/slash-commands/${encodeURIComponent(name)}/sync`,
    body,
  );
}

export async function importSlashCommand(
  body: SlashCommandImportRequest,
): Promise<SlashCommandMutationResponse> {
  return postJson<SlashCommandMutationResponse>("/slash-commands/review/import", body);
}

export async function resolveSlashCommandReview(
  body: SlashCommandResolveRequest,
): Promise<SlashCommandMutationResponse> {
  return postJson<SlashCommandMutationResponse>("/slash-commands/review/resolve", body);
}

export async function deleteSlashCommand(name: string): Promise<SlashCommandDeleteResponse> {
  return deleteJson<SlashCommandDeleteResponse>(`/slash-commands/${encodeURIComponent(name)}`);
}

export async function setSlashCommandTags(
  name: string,
  tags: string[],
): Promise<{ tags: string[] }> {
  return putJson<{ tags: string[] }>(
    `/slash-commands/${encodeURIComponent(name)}/tags`,
    { tags },
  );
}

export async function unmanageSlashCommand(name: string): Promise<{ ok: boolean }> {
  return postJson<{ ok: boolean }>(
    `/slash-commands/${encodeURIComponent(name)}/unmanage`,
    {},
  );
}



export async function setSlashCommandArchived(name: string, archived: boolean): Promise<void> {
  await postJson<void>(`/slash-commands/${encodeURIComponent(name)}/${archived ? "archive" : "unarchive"}`);
}
