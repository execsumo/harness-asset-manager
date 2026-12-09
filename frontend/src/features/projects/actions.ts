import type { components } from "../../api/generated";
import type { ProjectAsset, ProjectInventory } from "./model";

type Schema = components["schemas"];
export type ProjectActionRequest = (Schema["AssetPreviewRequest"] & {
  operation: "install" | "update" | "resync";
}) | Schema["PreferencePreviewRequest"] | Schema["UserImportPreviewRequest"];
export type ProjectEffectRequest = Extract<ProjectActionRequest, { operation: "import_to_user" | "copy_preferences" }>;
export type ProjectUserImportRequest = Extract<ProjectEffectRequest, { operation: "import_to_user" }>;

export function userImportRequest(asset: ProjectAsset, slug: string): ProjectUserImportRequest {
  return {
    operation: "import_to_user",
    source: asset.locator,
    destination: { ...asset.locator, scope: { kind: "user" }, slug },
    ...(asset.pin ? { revision: asset.pin.revision } : {}),
  };
}
export type ProjectActionPreview = Schema["AssetPreview"] | Schema["PreferencePreview"];
export type ProjectActionLocator = ProjectActionRequest["destination"];
export type ProjectPreferenceKey = Schema["PreferenceLocator"]["keys"][number];

export interface ProjectWriter {
  preview(projectId: string, request: ProjectActionRequest, signal: AbortSignal): Promise<ProjectActionPreview>;
  apply(projectId: string, request: Schema["ApplyRequest"], effect?: ProjectEffectRequest): Promise<Schema["ApplyResult"]>;
}

function sameScope(first: ProjectActionLocator["scope"], second: ProjectActionLocator["scope"]): boolean {
  return first.kind === "user" ? second.kind === "user"
    : second.kind === "project" && first.projectId === second.projectId;
}

function sameKeys(first: readonly ProjectPreferenceKey[], second: readonly ProjectPreferenceKey[]): boolean {
  return first.length === second.length && new Set(first).size === first.length
    && new Set(second).size === second.length && first.every((key) => second.includes(key));
}

export function sameLocator(first: ProjectActionLocator, second: ProjectActionLocator): boolean {
  if (!sameScope(first.scope, second.scope) || first.harness !== second.harness || first.family !== second.family) return false;
  return first.family === "configs" ? second.family === "configs" && sameKeys(first.keys, second.keys)
    : second.family !== "configs" && first.slug === second.slug;
}

export function projectAnchor({ destination, source }: ProjectActionRequest): string | undefined {
  if (destination.scope.kind === "project") return destination.scope.projectId;
  if (source?.scope.kind === "project") return source.scope.projectId;
}

export function previewMatches(request: ProjectActionRequest, preview: ProjectActionPreview, inventory: ProjectInventory): boolean {
  if (request.operation !== preview.operation || !sameLocator(request.destination, preview.destination)) return false;
  if (request.operation === "copy_preferences" && preview.operation === "copy_preferences") {
    const keys = preview.changes.map(({ key }) => key);
    return new Set(keys).size === keys.length && preview.changes.every(({ key, before, after }) =>
      request.destination.keys.includes(key) && (before === null || typeof before === "boolean") && typeof after === "boolean");
  }
  if (request.operation === "copy_preferences" || preview.operation === "copy_preferences") return false;
  if (request.operation === "import_to_user") {
    return preview.effect === "create" && (!request.revision || preview.pin.revision === request.revision);
  }
  if (preview.effect !== "no_change" && (preview.effect === "link") !== request.linkExisting) return false;
  if (request.operation !== "resync") return preview.pin.revision === request.revision;
  const pin = inventory.family !== "configs"
    ? inventory.items.find((item) => sameLocator(item.locator, request.destination))?.pin : undefined;
  return Boolean(pin && pin.sourceId === preview.pin.sourceId && pin.revision === preview.pin.revision
    && pin.installedDigest === preview.pin.installedDigest);
}
