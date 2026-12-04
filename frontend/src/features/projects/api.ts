import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";

import { ApiError, deleteJson, fetchJson, patchJson, postJson, putJson } from "../../api/http";
import type { components } from "../../api/generated";
import { sameLocator, type ProjectWriter } from "./actions";
import {
  projectKeys, type Project, type ProjectAsset, type ProjectCreate, type ProjectInventory, type ProjectInventoryLocator, type ProjectInventoryReader,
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

type Schema = components["schemas"];

export const projectTransferWriter: ProjectWriter = {
  preview(projectId, request, signal) {
    if ((request.operation === "copy_preferences" || request.operation === "import_to_user") || request.destination.scope.kind !== "project"
      || request.destination.scope.projectId !== projectId) {
      throw new Error("This transfer requires a destination in the current project.");
    }
    const body: Schema["ProjectTransferPreviewRequest"] = request;
    return postJson<Schema["AssetPreview"]>(`${projectResource(projectId)}/preview`, body, { signal });
  },
  apply: (projectId, request) => postJson<Schema["ApplyResult"]>(`${projectResource(projectId)}/apply`, request),
};

export const projectEffectWriter: ProjectWriter = {
  preview(projectId, request, signal) {
    const resource = projectResource(projectId);
    if (request.operation === "copy_preferences") {
      return postJson<Schema["PreferencePreview"]>(`${resource}/copy-preferences/preview`, request, { signal });
    }
    if (request.operation === "import_to_user") {
      return postJson<Schema["AssetPreview"]>(`${resource}/import-to-user/preview`, request, { signal });
    }
    throw new Error("Select a project import or preference copy.");
  },
  apply(projectId, request, effect) {
    if (!effect) throw new Error("Preview the project change before applying it.");
    const resource = effect.operation === "copy_preferences" ? "copy-preferences" : "import-to-user";
    return postJson<Schema["ApplyResult"]>(`${projectResource(projectId)}/${resource}/apply`, {
      token: request.token, confirmed: true, source: effect.source, destination: effect.destination,
    });
  },
};

export function captureProjectRevision(projectId: string, request: Schema["CaptureRevisionRequest"], signal: AbortSignal) {
  const anchor = request.source.scope.kind === "project" ? request.source.scope.projectId : projectId;
  return postJson<Schema["CaptureRevisionResult"]>(`${projectResource(anchor)}/capture`, request, { signal });
}

export function checkProjectUpdates(projectId: string, target: Schema["AssetLocator"], signal: AbortSignal) {
  return postJson<Schema["CheckUpdatesResult"]>(`${projectResource(projectId)}/check-updates`, { target }, { signal });
}

export function reconnectProjectSource(projectId: string, request: Schema["ReconnectSourceRequest"]) {
  return postJson<Schema["ReconnectSourceResult"]>(`${projectResource(projectId)}/reconnect-source`, request);
}

export function useProjectRegistry(enabled = true) {
  return useQuery({
    queryKey: projectKeys.registry,
    enabled,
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

// Keep these contracts local until OpenAPI includes the edit operations.
export type ProjectDocumentLocator = Omit<ProjectAsset["locator"], "scope"> & {
  scope: ProjectInventoryLocator["scope"];
};

export type ProjectDocument = {
  locator: ProjectDocumentLocator;
  relativePath: string;
  content: string;
  digest: string;
};

type ExpectedRevision =
  | { expectedDigest: string }
  | { expectedDigest: null; expectedLocationRevision: number };

type PreferenceValues = Schema["PreferenceValues"];
export type ProjectPreferences = { values: PreferenceValues; digest: string | null };
export type ProjectPreferencesLocator = ProjectInventoryLocator & { harness: "claude"; family: "configs" };

function projectEditPath({ scope, harness, family }: ProjectInventoryLocator, slug?: string) {
  const base = `${projectResource(scope.projectId)}/edit/${harness}/${family}`;
  return slug === undefined ? base : `${base}/${encodeURIComponent(slug)}`;
}

function checkedProjectDocument(result: ProjectDocument, locator: ProjectDocumentLocator, relativePath: string) {
  if (!result?.locator || !sameLocator(locator, result.locator) || result.relativePath !== relativePath
    || typeof result.content !== "string" || !result.digest) {
    throw new Error("The document response does not match the selected project file.");
  }
  return result;
}

export async function readProjectDocument(locator: ProjectDocumentLocator, relativePath: string, signal: AbortSignal) {
  const result = await fetchJson<ProjectDocument>(projectEditPath(locator, locator.slug), { signal });
  return checkedProjectDocument(result, locator, relativePath);
}

export async function writeProjectDocument(locator: ProjectDocumentLocator, relativePath: string,
  content: string, expected: ExpectedRevision) {
  const result = await putJson<ProjectDocument>(projectEditPath(locator, locator.slug), { content, ...expected });
  return checkedProjectDocument(result, locator, relativePath);
}

export function readProjectPreferences(locator: ProjectPreferencesLocator, signal: AbortSignal) {
  return fetchJson<ProjectPreferences>(projectEditPath(locator), { signal });
}

export function writeProjectPreferences(locator: ProjectPreferencesLocator, values: PreferenceValues, expected: ExpectedRevision) {
  return putJson<ProjectPreferences>(projectEditPath(locator), { values, ...expected });
}
