import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";

import { ApiError, deleteJson, fetchJson, patchJson, postJson } from "../../api/http";
import {
  projectKeys, type Project, type ProjectCreate, type ProjectInventory, type ProjectInventoryReader,
  type ProjectRegistry, type ProjectUpdate,
} from "./model";

export const PROJECT_REMOTE_MESSAGE = "Projects are available only when connected locally.";

export function isProjectRemote(error: unknown): boolean {
  return error instanceof ApiError && error.status === 403;
}

function projectResource(projectId: string): string {
  return `/projects/${encodeURIComponent(projectId)}`;
}

export const readProjectInventory: ProjectInventoryReader = ({ scope, harness, family }, signal) =>
  fetchJson<ProjectInventory>(`${projectResource(scope.projectId)}/inventory/${harness}/${family}`, { signal });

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
      if (change.kind === "update") return patchJson<Project>(projectResource(change.projectId), change.changes);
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
