import type { components } from "../../api/generated";

type Schema = components["schemas"];

export type Project = Schema["ProjectRecord"];
export type ProjectCreate = Schema["ProjectCreate"];
export type ProjectUpdate = Schema["ProjectUpdate"];
export type ProjectRegistry = Schema["ProjectRegistryResponse"];
export type ProjectTarget = Schema["ProjectTarget"];
export type ProjectHarness = ProjectTarget["harness"];
export type ProjectObservedTarget = Schema["ProjectObservedTarget"];
export type ProjectObservedFamily = ProjectObservedTarget["family"];
export type ProjectFamily = ProjectTarget["family"] | ProjectObservedFamily;
export type ProjectAsset = Schema["ProjectAsset"];
export type ProjectAssetsInventory = Schema["ProjectAssetsInventory"];
export type ProjectObservedAsset = Schema["ProjectObservedAsset"];
export type ProjectObservedInventory = Schema["ProjectObservedInventory"];
export type ProjectInventory = ProjectAssetsInventory | Schema["ProjectPreferencesInventory"];
export type ProjectReadInventory = ProjectInventory | ProjectObservedInventory;

export function isObservedProjectFamily(family: ProjectFamily): family is ProjectObservedFamily {
  return family === "mcp" || family === "hooks";
}

export function isObservedProjectInventory(inventory: ProjectReadInventory): inventory is ProjectObservedInventory {
  return isObservedProjectFamily(inventory.family);
}

export interface ProjectInventoryLocator<Family extends ProjectFamily = ProjectTarget["family"]> {
  scope: Schema["ProjectScope"];
  harness: ProjectHarness;
  family: Family;
}

export type ProjectInventoryReader = (
  locator: ProjectInventoryLocator<ProjectFamily>,
  signal: AbortSignal,
) => Promise<ProjectReadInventory>;

export function readScopedProjectInventory(
  reader: ProjectInventoryReader, locator: ProjectInventoryLocator, signal: AbortSignal,
): Promise<ProjectInventory>;
export function readScopedProjectInventory(
  reader: ProjectInventoryReader, locator: ProjectInventoryLocator<ProjectFamily>, signal: AbortSignal,
): Promise<ProjectReadInventory>;
export async function readScopedProjectInventory(
  reader: ProjectInventoryReader, locator: ProjectInventoryLocator<ProjectFamily>, signal: AbortSignal,
): Promise<ProjectReadInventory> {
  const inventory = await reader(locator, signal);
  const matches = (candidate: ProjectReadInventory | ProjectAsset["locator"]) => candidate?.scope?.kind === "project"
    && candidate.scope.projectId === locator.scope.projectId && candidate.harness === locator.harness
    && candidate.family === locator.family;

  const validObservedAsset = (asset: ProjectObservedAsset) => typeof asset?.id === "string" && asset.id.length > 0
    && typeof asset.name === "string" && typeof asset.relativePath === "string"
    && (asset.description == null || typeof asset.description === "string");

  if (!matches(inventory) || (inventory.family !== "configs" && (!Array.isArray(inventory.items)
    || (isObservedProjectInventory(inventory) ? !inventory.items.every(validObservedAsset)
      : inventory.items.some((asset) => !matches(asset?.locator)))))) {
    throw new Error("The inventory response does not match this project target.");
  }
  return inventory;
}

export const projectKeys = {
  all: ["project"] as const,
  registry: ["project", "registry"] as const,
  checkout: (projectId: string) => ["project", "checkout", projectId] as const,
  inventory: ({ scope, harness, family }: ProjectInventoryLocator<ProjectFamily>) =>
    [...projectKeys.checkout(scope.projectId), "inventory", harness, family] as const,
  edit: ({ scope, harness, family }: ProjectInventoryLocator, slug?: string) =>
    [...projectKeys.checkout(scope.projectId), "edit", harness, family, slug ?? null] as const,
};

export function isProjectInventoryKeyForFamily(key: readonly unknown[], family: ProjectFamily): boolean {
  const [root, scope, projectId, kind, harness, queryFamily] = key;
  return key.length === 6 && root === projectKeys.all[0] && scope === "checkout"
    && typeof projectId === "string" && kind === "inventory" && (harness === "claude" || harness === "codex")
    && queryFamily === family;
}

export const projectFamilies = {
  skills: { segment: "skills", label: "Skills" },
  agents: { segment: "agents", label: "Agents" },
  slash_commands: { segment: "slash-commands", label: "Slash Commands" },
  mcp: { segment: "mcp", label: "MCP" },
  hooks: { segment: "hooks", label: "Hooks" },
  configs: { segment: "configs", label: "Configs" },
} satisfies Record<ProjectFamily, { segment: string; label: string }>;

export const projectHarnessLabels = {
  claude: "Claude Code",
  codex: "Codex CLI",
} satisfies Record<ProjectHarness, string>;

export const projectRootLabels = {
  available: "Available",
  missing: "Checkout missing",
  replaced: "Checkout replaced",
  device_changed: "Filesystem ID changed",
  unavailable: "Checkout unavailable",
} satisfies Record<Project["rootStatus"], string>;

export const projectFamilyOrder = Object.keys(projectFamilies) as ProjectFamily[];
export const projectSlugPattern = String.raw`[a-z0-9](?:[a-z0-9_\-]{0,126}[a-z0-9])?`;
export const PROJECT_SETTINGS_ANCHOR = "projects";
export const PROJECT_SETTINGS_PATH = `/settings#${PROJECT_SETTINGS_ANCHOR}`;
export const LEGACY_PROJECT_SETTINGS_PATH = "/settings/projects";
export const LEGACY_PROJECT_WORKSPACE_ROUTE = "/projects/:projectId/:family?/:harness?";

export function projectFamilyFromSegment(segment: string | undefined): ProjectFamily | undefined {
  return projectFamilyOrder.find((family) => projectFamilies[family].segment === segment);
}

export function projectLocationRevision(project: Project & { locationRevision?: number }): number {
  return project.locationRevision ?? 0;
}
