import type { components } from "../../api/generated";

type Schema = components["schemas"];

export type Project = Schema["ProjectRecord"];
export type ProjectCreate = Schema["ProjectCreate"];
export type ProjectUpdate = Schema["ProjectUpdate"];
export type ProjectRegistry = Schema["ProjectRegistryResponse"];
export type ProjectTarget = Schema["ProjectTarget"];
export type ProjectHarness = ProjectTarget["harness"];
export type ProjectFamily = ProjectTarget["family"];
export type ProjectAsset = Schema["ProjectAsset"];
export type ProjectAssetsInventory = Schema["ProjectAssetsInventory"];
export type ProjectInventory = ProjectAssetsInventory | Schema["ProjectPreferencesInventory"];

export interface ProjectInventoryLocator {
  scope: Schema["ProjectScope"];
  harness: ProjectHarness;
  family: ProjectFamily;
}

export type ProjectInventoryReader = (
  locator: ProjectInventoryLocator,
  signal: AbortSignal,
) => Promise<ProjectInventory>;

export async function readScopedProjectInventory(
  reader: ProjectInventoryReader, locator: ProjectInventoryLocator, signal: AbortSignal,
): Promise<ProjectInventory> {
  const inventory = await reader(locator, signal);
  const matches = (candidate: ProjectInventory | ProjectAsset["locator"]) => candidate?.scope?.kind === "project"
    && candidate.scope.projectId === locator.scope.projectId && candidate.harness === locator.harness
    && candidate.family === locator.family;

  if (!matches(inventory) || (inventory.family !== "configs"
    && (!Array.isArray(inventory.items) || inventory.items.some((asset) => !matches(asset?.locator))))) {
    throw new Error("The inventory response does not match this project target.");
  }
  return inventory;
}

export const projectKeys = {
  registry: ["project", "registry"] as const,
  checkout: (projectId: string) => ["project", "checkout", projectId] as const,
  inventory: ({ scope, harness, family }: ProjectInventoryLocator) =>
    [...projectKeys.checkout(scope.projectId), "inventory", harness, family] as const,
  edit: ({ scope, harness, family }: ProjectInventoryLocator, slug?: string) =>
    [...projectKeys.checkout(scope.projectId), "edit", harness, family, slug ?? null] as const,
};

export const projectFamilies = {
  skills: { segment: "skills", label: "Skills" },
  agents: { segment: "agents", label: "Agents" },
  slash_commands: { segment: "slash-commands", label: "Slash Commands" },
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
  unavailable: "Checkout unavailable",
} satisfies Record<Project["rootStatus"], string>;

export const projectFamilyOrder = Object.keys(projectFamilies) as ProjectFamily[];
export const projectSlugPattern = String.raw`[a-z0-9](?:[a-z0-9_\-]{0,126}[a-z0-9])?`;
export const PROJECT_SETTINGS_PATH = "/settings/projects";
export const PROJECT_ADD_PATH = `${PROJECT_SETTINGS_PATH}?add=1`;
export const PROJECT_WORKSPACE_ROUTE = "/projects/:projectId/:family?/:harness?";

export function projectFamilyFromSegment(segment: string | undefined): ProjectFamily | undefined {
  return projectFamilyOrder.find((family) => projectFamilies[family].segment === segment);
}

export function projectHarnessFromSegment(segment: string | undefined): ProjectHarness | undefined {
  if (segment === "claude" || segment === "codex") return segment;
}

export function projectWorkspacePath(projectId: string, family: ProjectFamily, harness?: ProjectHarness): string {
  const path = `/projects/${encodeURIComponent(projectId)}/${projectFamilies[family].segment}`;
  return harness ? `${path}/${harness}` : path;
}

export function projectLocationRevision(project: Project & { locationRevision?: number }): number {
  return project.locationRevision ?? 0;
}
