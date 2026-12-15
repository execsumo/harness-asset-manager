import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";

import { ApiError, errorMessage, fetchJson, postJson, putJson } from "../../api/http";
import type { components } from "../../api/generated";
import { isProjectRemote, PROJECT_REMOTE_MESSAGE } from "./api";
import { projectKeys, type Project, type ProjectRegistry } from "./model";

export type ProjectLocation = Project & { locationRevision?: number };

export interface ProjectRecoveryTransaction {
  transactionId: string;
  purpose: string;
  status: "confirmable" | "manual";
  relativePaths: string[];
  retainedPath?: string;
  guidance: string;
}

interface ProjectRecovery {
  transactions: ProjectRecoveryTransaction[];
  guidance: string | null;
}

type ProjectWriteSettings = components["schemas"]["ProjectWriteSettings"];
const writeSettingsKey = ["project", "write-settings"] as const;

function projectResource(projectId: string) {
  return `/projects/${encodeURIComponent(projectId)}`;
}

export function projectLifecycleMessage(error: unknown, fallback: string): string {
  if (isProjectRemote(error)) return PROJECT_REMOTE_MESSAGE;
  if (error instanceof ApiError && error.status === 404) return fallback;
  return errorMessage(error, fallback);
}

export function canRelinkProject(project: Project) {
  return ["missing", "replaced", "device_changed"].includes(project.rootStatus);
}

export async function relinkProject(
  client: QueryClient, projectId: string, root: string, deviceChangeReview?: string,
): Promise<void> {
  const project = await postJson<ProjectLocation>(`${projectResource(projectId)}/relink`, {
    root, ...(deviceChangeReview ? { deviceChangeReview } : {}),
  });
  if (project?.id !== projectId) throw new Error("The relink response did not match this project.");
  const registry = { queryKey: projectKeys.registry, exact: true };
  const checkout = { queryKey: projectKeys.checkout(projectId) };
  await Promise.all([client.cancelQueries(registry), client.cancelQueries(checkout)]);
  client.setQueryData<ProjectRegistry>(projectKeys.registry, (current) => current && ({
    ...current,
    projects: current.projects.map((record) => record.id === projectId ? project : record),
  }));
  await Promise.all([client.invalidateQueries(registry), client.invalidateQueries(checkout)]);
}

export function projectRecoveryKey(project: ProjectLocation) {
  return [...projectKeys.checkout(project.id), "recovery", project.locationRevision ?? 0, project.rootStatus, project.deviceChangeReview ?? null] as const;
}

export function useProjectRecovery(project: ProjectLocation) {
  return useQuery({
    queryKey: projectRecoveryKey(project),
    queryFn: async ({ signal }) => {
      const recovery = await fetchJson<ProjectRecovery>(`${projectResource(project.id)}/recovery`, { signal });
      if (!Array.isArray(recovery?.transactions)) throw new Error("The server returned an invalid project recovery response.");
      return recovery;
    },
  });
}

export async function confirmProjectRecovery(client: QueryClient, projectId: string, transactionId: string): Promise<void> {
  await postJson<void>(`${projectResource(projectId)}/recovery/${encodeURIComponent(transactionId)}/confirm`, { confirmed: true });
  // The recovery flag can be reported by any inventory in this checkout.
  const checkout = projectKeys.checkout(projectId);
  await Promise.all([
    client.invalidateQueries({ queryKey: [...checkout, "recovery"] }),
    client.invalidateQueries({ queryKey: [...checkout, "inventory"] }),
  ]);
}

export function useProjectWriteSettings() {
  return useQuery({
    queryKey: writeSettingsKey,
    queryFn: async ({ signal }) => {
      return checkedWriteSettings(await fetchJson<ProjectWriteSettings>("/projects/write-settings", { signal }));
    },
  });
}

function checkedWriteSettings(settings: ProjectWriteSettings) {
  if (!settings?.transfers || !settings.userImports || !settings.preferenceCopies) {
    throw new Error("The server returned an invalid project write settings response.");
  }
  return settings;
}

export function useSetProjectWriteCapability() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ capability, enabled }: { capability: "user-imports" | "asset-changes"; enabled: boolean }) => (
      checkedWriteSettings(await putJson<ProjectWriteSettings>(`/projects/write-settings/${capability}`, { enabled }))
    ),
    onSuccess: async (settings) => {
      await client.cancelQueries({ queryKey: writeSettingsKey });
      client.setQueryData(writeSettingsKey, settings);
      await client.invalidateQueries({ queryKey: projectKeys.registry, exact: true });
    },
  });
}
