import type { components } from "../../api/generated";
import type { ProjectInventory, ProjectInventoryLocator, ProjectRegistry, ProjectTarget } from "./model";

type Schema = components["schemas"];
export type ProjectActionRequest = (Schema["AssetPreviewRequest"] & {
  operation: "install" | "update" | "resync";
}) | Schema["PreferencePreviewRequest"] | Schema["UserImportPreviewRequest"];
export type ProjectEffectRequest = Extract<ProjectActionRequest, { operation: "import_to_user" | "copy_preferences" }>;
export type ProjectActionPreview = Schema["AssetPreview"] | Schema["PreferencePreview"];
export type ProjectActionLocator = ProjectActionRequest["destination"];
export type ProjectPreferenceKey = Schema["PreferenceLocator"]["keys"][number];
const preferenceKeys = ["showTurnDuration", "spinnerTipsEnabled"] satisfies ProjectPreferenceKey[];

export interface ProjectWriter {
  preview(projectId: string, request: ProjectActionRequest, signal: AbortSignal): Promise<ProjectActionPreview>;
  apply(projectId: string, request: Schema["ApplyRequest"], effect?: ProjectEffectRequest): Promise<Schema["ApplyResult"]>;
}

export interface ProjectActions {
  writer: ProjectWriter;
  /** Return only authorized choices backed by known locators, revisions and available preference keys. */
  getOptions(context: { inventory: ProjectInventory; target: ProjectTarget; registry: ProjectRegistry }): readonly ProjectActionRequest[];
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

export function actionFitsInventory(option: ProjectActionRequest, locator: ProjectInventoryLocator,
  inventory: ProjectInventory, target: ProjectTarget, registry: ProjectRegistry): boolean {
  const inView = (candidate: ProjectActionLocator) => sameScope(candidate.scope, locator.scope)
    && candidate.harness === locator.harness && candidate.family === locator.family;

  if (option.operation === "copy_preferences") {
    const { destination, source } = option;
    const canReadOrWrite = ({ scope, harness }: ProjectActionLocator) => scope.kind === "user"
      || registry.projects.some((project) => project.id === scope.projectId && project.rootStatus === "available"
        && project.enabledHarnesses.includes(harness));
    return (inView(destination) || inView(source)) && !sameScope(source.scope, destination.scope)
      && canReadOrWrite(source) && canReadOrWrite(destination)
      && destination.keys.length > 0 && sameKeys(source.keys, destination.keys)
      && destination.keys.every((key) => preferenceKeys.includes(key) && target.preferenceKeys.includes(key));
  }
  const { destination, source } = option;
  if (option.operation === "import_to_user") {
    return inventory.family !== "configs" && inView(option.source) && option.destination.scope.kind === "user"
      && option.source.harness === option.destination.harness && option.source.family === option.destination.family
      && inventory.items.some((item) => sameLocator(item.locator, option.source)
        && (item.localStatus === "unmanaged" || item.localStatus === "pinned"));
  }
  if (!inView(destination) || inventory.family === "configs") return false;
  const asset = inventory.items.find((item) => sameLocator(item.locator, destination));
  if (option.operation === "install") {
    return Boolean(source && source.family === destination.family && !sameScope(source.scope, destination.scope) && option.revision);
  }
  if (!asset?.pin || asset.localStatus === "collision" || asset.localStatus === "invalid") return false;
  if (option.operation === "resync") return !source && (!option.revision || option.revision === asset.pin.revision);
  return Boolean(option.revision && option.revision !== asset.pin.revision && (!source || source.family === destination.family));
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
