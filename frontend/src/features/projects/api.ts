import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";

import { ApiError, authHeaders, deleteJson, fetchJson, postJson, WRITE_TIMEOUT_MS } from "../../api/http";
import { apiPath } from "../../api/paths";
import { projectKeys, type Project, type ProjectCreate, type ProjectRegistry, type ProjectUpdate } from "./model";

export const PROJECT_REMOTE_MESSAGE = "Projects are available only when connected locally.";

export function isProjectRemote(error: unknown): boolean {
  return error instanceof ApiError && error.status === 403;
}

function projectResource(projectId: string): string {
  return `/projects/${encodeURIComponent(projectId)}`;
}

// The shared HTTP client does not expose PATCH. Keep this adapter scoped to registry metadata.
async function updateProject(projectId: string, changes: ProjectUpdate): Promise<Project> {
  const signal = AbortSignal.timeout(WRITE_TIMEOUT_MS);
  try {
    const response = await fetch(apiPath(projectResource(projectId)), {
      method: "PATCH",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(changes),
      signal,
    });
    if (response.ok) return (await response.json()) as Project;

    const payload = (await response.json().catch(() => null)) as {
      code?: string;
      error?: string;
      detail?: string | { msg: string }[];
    } | null;
    const detail = typeof payload?.detail === "string" ? payload.detail : payload?.detail?.[0]?.msg;
    throw new ApiError(payload?.error ?? detail ?? "Project update failed.", payload?.code ?? "request_failed", response.status);
  } catch (error) {
    if (signal.aborted) throw new ApiError("The server did not respond in time.", "timeout", 0);
    if (error instanceof TypeError) throw new ApiError("Could not reach the server.", "network_error", 0);
    throw error;
  }
}

export function useProjectRegistry() {
  return useQuery({
    queryKey: projectKeys.registry,
    queryFn: ({ signal }) => fetchJson<ProjectRegistry>("/projects", { signal }),
  });
}

export async function refreshProjectQueries(client: QueryClient, projectId?: string): Promise<void> {
  await client.invalidateQueries({ queryKey: projectKeys.registry, exact: true });
  const registry = client.getQueryState<ProjectRegistry>(projectKeys.registry);
  if (projectId && registry?.status === "success" && registry.data?.projects.some(({ id, rootStatus }) => id === projectId && rootStatus === "available")) {
    await client.invalidateQueries({ queryKey: projectKeys.checkout(projectId) });
  }
}

type RegistryChange =
  | { kind: "register"; record: ProjectCreate }
  | { kind: "update"; projectId: string; changes: ProjectUpdate }
  | { kind: "unregister"; projectId: string };

export function useChangeProjectRegistry() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (change: RegistryChange) => {
      if (change.kind === "register") return postJson<Project>("/projects", change.record);
      if (change.kind === "update") return updateProject(change.projectId, change.changes);
      await deleteJson<void>(projectResource(change.projectId));
    },
    onSuccess: async (_record, change) => {
      if (change.kind === "unregister") client.removeQueries({ queryKey: projectKeys.checkout(change.projectId) });
      await client.invalidateQueries({ queryKey: projectKeys.registry, exact: true });
    },
    onError: async (error) => {
      if (isProjectRemote(error)) await client.invalidateQueries({ queryKey: projectKeys.registry, exact: true });
    },
  });
}
