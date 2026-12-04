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
