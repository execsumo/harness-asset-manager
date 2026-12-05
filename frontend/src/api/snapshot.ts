import { ApiError, errorMessage, fetchJson, fetchJsonWithHeaders, type RequestOptions } from "./http";

const USER_STORE_REVISION_HEADER = "X-HAM-User-Store-Revision";

export interface UserStoreRead {
  userStoreRevision?: string | null;
}

/** Snapshot is independently cached so a project-context read never starts reconciliation. */
export function userReadPath(path: string, snapshot: boolean, includeArchived = false): string {
  const params = new URLSearchParams();
  if (includeArchived) params.set("include_archived", "true");
  if (snapshot) params.set("snapshot", "true");
  return params.size ? `${path}?${params}` : path;
}

export function userReadKey<T extends readonly unknown[]>(key: T, snapshot: boolean) {
  return snapshot ? [...key, "snapshot"] as const : key;
}
/** Store the response's revision on the same cache entry as its payload. */
export async function fetchUserStoreRead<T extends object>(
  path: string,
  { snapshot, includeArchived, ...options }: RequestOptions & { snapshot: boolean; includeArchived?: boolean },
): Promise<T & UserStoreRead> {
  const readPath = userReadPath(path, snapshot, includeArchived);
  if (!snapshot) return fetchJson<T>(readPath, options);
  const { data, headers } = await fetchJsonWithHeaders<T>(readPath, options);
  return { ...data, userStoreRevision: headers?.get(USER_STORE_REVISION_HEADER) || null };
}

export function userStoreWriteOptions(revision: string | null | undefined): RequestOptions | undefined {
  if (revision === null) {
    throw new Error("The User store revision is unavailable. Refresh the data, then reopen this User detail before trying again.");
  }
  return revision === undefined ? undefined : { headers: { [USER_STORE_REVISION_HEADER]: revision } };
}

export function userStoreWriteError(error: unknown, fallback: string): string {
  if (error instanceof ApiError && error.code === "stale_preview") {
    return "The User store changed since this detail was reviewed. Refresh the data and reopen this User detail before trying again.";
  }
  return errorMessage(error, fallback);
}
